import { z } from 'zod'
import type { FormCalculationSpec, FormDateFormat, FormFormatSpec } from './form-author'
import { formCalculationSpecSchema, formDateFormatSchema, formFormatSpecSchema } from './form-author'

export const FORM_TEXT_LIMIT = 256
export type FormCopyRect = [number, number, number, number]
export type FormCopyFieldKind = 'text' | 'checkbox' | 'choice' | 'radio' | 'date' | 'signature'

function parseComparableNumber(raw: string): number | null {
  let t = raw.trim()
  if (!t) return null
  let neg = false
  if (t.startsWith('(') && t.endsWith(')')) { neg = true; t = t.slice(1, -1).trim() }
  if (t.endsWith('%')) t = t.slice(0, -1).trim()
  if (t.startsWith('-')) { neg = true; t = t.slice(1).trim() }
  if (t.endsWith('-')) { neg = true; t = t.slice(0, -1).trim() }
  t = t.replace(/^[^0-9.-]+/, '').replace(/,/g, '')
  if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(t)) return null
  const n = Number(t)
  if (!Number.isFinite(n)) return null
  return neg ? -n : n
}

export function valuesMatchFormRequest(
  kind: FormCopyFieldKind,
  requested: string | boolean,
  actual: string | boolean
): boolean {
  if (requested === actual) return true
  if (typeof requested !== 'string' || typeof actual !== 'string') return false
  if (kind === 'text') {
    const a = parseComparableNumber(requested)
    const b = parseComparableNumber(actual)
    return a !== null && b !== null && Math.abs(a - b) <= 1e-6
  }
  if (kind === 'date') {
    return requested.trim().length > 0 && actual.trim().length > 0
  }
  return false
}

/** A native field and its visible widget positions on one physical page. */
export interface FormCopyField {
  id: string
  label: string
  kind: FormCopyFieldKind
  value: string | boolean
  /** Radio choices also identify the individual widget on the page. */
  options?: { value: string; label: string; rect?: FormCopyRect }[]
  /** Normalized top-left rectangle: x, y, width, height. */
  rect: FormCopyRect
  name?: string
  description?: string
  required?: boolean
  read_only?: boolean
  signed?: boolean
  date_format?: FormDateFormat
  format?: FormFormatSpec
  calculation?: FormCalculationSpec
  dependencies?: string[]
  allow_override?: boolean
  overridden?: boolean
  calculated_value?: string
}

export interface FormRecalculatedField {
  name: string
  field_id: string
  page_index: number
  before: string
  after: string
  calculated_value: string
  overridden: boolean
  dependencies: string[]
  changed?: boolean
}

export interface FormCopyFields {
  source_sha256: string
  page_count: number
  page_index: number
  fields: FormCopyField[]
  field_count: number
  page_png?: string
}

export interface FormCopySelection {
  sourceId: string
  name: string
}

export interface FormCopyChange {
  page_index: number
  source_sha256: string
  field_id: string
  value: string | boolean
}

export interface FormCopyPreview {
  source_sha256: string
  page_count: number
  page_index: number
  field_id: string
  before: string | boolean
  after: string | boolean
  rect: FormCopyField['rect']
  preview_id: string
  before_png?: string
  after_png?: string
  recalculated?: FormRecalculatedField[]
}

export interface FormCopySaved {
  output: string
  outputSha256: string
}

export interface FormBatchChange {
  page_index: number
  field_id: string
  value: string | boolean
}

export interface FormBatchPlan {
  source_sha256: string
  changes: FormBatchChange[]
  preview_field_id?: string
  overrides?: Record<string, string>
  reset_overrides?: string[]
}

export interface FormBatchResultChange {
  page_index: number
  field_id: string
  label: string
  kind: FormCopyField['kind']
  rect: FormCopyField['rect']
  before: string | boolean
  after: string | boolean
}

export interface FormBatchPreview {
  source_sha256: string
  page_count: number
  preview_id: string
  changes: FormBatchResultChange[]
  preview_field_id?: string
  before_png?: string
  after_png?: string
  recalculated?: FormRecalculatedField[]
}

export interface FormCalcPreviewResult {
  source_sha256: string
  page_count: number
  order: string[]
  recalculated: FormRecalculatedField[]
}

const shaSchema = z.string().regex(/^[0-9a-f]{64}$/)
const pageCountSchema = z.number().int().min(1).max(1_000_000)
const pageIndexSchema = z.number().int().min(0).max(999_999)
const fieldIdSchema = z.string().min(1).max(256)
const formValueSchema = z.union([z.string().max(FORM_TEXT_LIMIT), z.boolean()])
const pngSchema = z.string().min(12).max(2_000_000)
  .regex(/^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/)
const rectSchema = z.tuple([z.number().finite(), z.number().finite(),
  z.number().finite(), z.number().finite()])
  .refine(([x, y, w, h]) => x >= 0 && y >= 0 && w > 0 && h > 0 &&
    x + w <= 1.00001 && y + h <= 1.00001)
const optionText = z.string().min(1).max(120).regex(/^[ -~]+$/).refine(text => !!text.trim())
function distinctOptions(options: { value: string; label: string }[]): boolean {
  const values = new Set(options.map(option => option.value))
  return values.size === options.length && new Set(options.map(option => option.label)).size === options.length &&
    options.every(option => option.label === option.value || !values.has(option.label))
}
export const formChoiceOptionsSchema = z.array(z.object({ value: optionText, label: optionText }))
  .min(1).max(100).refine(distinctOptions)
const formRadioOptionsSchema = z.array(z.object({
  value: z.string().regex(/^[A-Za-z0-9_.-]{1,120}$/), label: optionText, rect: rectSchema
})).min(1).max(100).refine(opts => distinctOptions(opts) &&
  opts.every((option, i) => option.value !== 'Off' && opts.slice(0, i).every(other => {
    const [left, top, width, height] = option.rect
    const [otherLeft, otherTop, otherWidth, otherHeight] = other.rect
    return left >= otherLeft + otherWidth || otherLeft >= left + width ||
      top >= otherTop + otherHeight || otherTop >= top + height
  })))

const optionalMeta = {
  name: z.string().max(120).optional(),
  description: z.string().max(256).optional(),
  required: z.boolean().optional(),
  read_only: z.boolean().optional(),
  signed: z.boolean().optional(),
  date_format: formDateFormatSchema.optional(),
  format: formFormatSpecSchema.optional(),
  calculation: formCalculationSpecSchema.optional(),
  dependencies: z.array(z.string().max(120)).optional(),
  allow_override: z.boolean().optional(),
  overridden: z.boolean().optional(),
  calculated_value: z.string().max(FORM_TEXT_LIMIT).optional()
}

const fieldBase = z.object({ id: fieldIdSchema, label: z.string().max(256), rect: rectSchema, ...optionalMeta })

export const formCopyFieldSchema = z.discriminatedUnion('kind', [
  fieldBase.extend({ kind: z.literal('text'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('date'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('signature'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('checkbox'), value: z.boolean(), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('choice'), value: z.string().max(FORM_TEXT_LIMIT), options: formChoiceOptionsSchema }),
  fieldBase.extend({ kind: z.literal('radio'), value: z.string().max(FORM_TEXT_LIMIT), options: formRadioOptionsSchema })
]).refine(field => {
  if (field.kind !== 'radio' && field.kind !== 'choice') return true
  if (field.value !== '' && !field.options.some(option => option.value === field.value)) return false
  if (field.kind !== 'radio') return true
  const left = Math.min(...field.options.map(o => o.rect[0]))
  const top = Math.min(...field.options.map(o => o.rect[1]))
  const right = Math.max(...field.options.map(o => o.rect[0] + o.rect[2]))
  const bottom = Math.max(...field.options.map(o => o.rect[1] + o.rect[3]))
  return [left, top, right - left, bottom - top].every((edge, i) => Math.abs(edge - field.rect[i]) < 0.00003)
})

export const formRecalculatedFieldSchema = z.object({
  name: z.string().max(120),
  field_id: fieldIdSchema,
  page_index: pageIndexSchema,
  before: z.string().max(FORM_TEXT_LIMIT),
  after: z.string().max(FORM_TEXT_LIMIT),
  calculated_value: z.string().max(FORM_TEXT_LIMIT),
  overridden: z.boolean(),
  dependencies: z.array(z.string().max(120)),
  changed: z.boolean().optional()
})

const baseSchema = z.object({
  source_sha256: shaSchema, page_count: pageCountSchema, page_index: pageIndexSchema
}).refine(({ page_count, page_index }) => page_index < page_count)

export const formCopyFieldsSchema = baseSchema.safeExtend({
  fields: z.array(formCopyFieldSchema).max(500), field_count: z.number().int().min(0).max(500),
  page_png: pngSchema.optional()
}).refine(({ fields, field_count }) => fields.length === field_count &&
  new Set(fields.map(field => field.id)).size === fields.length)

export const formCopyPreviewSchema = baseSchema.safeExtend({
  field_id: fieldIdSchema, before: formValueSchema, after: formValueSchema,
  rect: rectSchema, preview_id: z.string().min(1).max(256),
  before_png: pngSchema.optional(), after_png: pngSchema.optional(),
  recalculated: z.array(formRecalculatedFieldSchema).optional()
}).refine(({ before, after }) => typeof before === typeof after)

export const formCopyApplySchema = formCopyPreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: shaSchema
})

const batchChangeSchema = z.object({
  page_index: pageIndexSchema, field_id: fieldIdSchema, value: formValueSchema
})

export const formBatchPlanSchema = z.object({
  source_sha256: shaSchema,
  changes: z.array(batchChangeSchema).max(24),
  preview_field_id: fieldIdSchema.optional(),
  overrides: z.record(z.string(), z.string().max(FORM_TEXT_LIMIT)).optional(),
  reset_overrides: z.array(z.string().max(120)).optional()
}).refine(({ changes, overrides, reset_overrides }) =>
  (changes.length >= 1 || (overrides && Object.keys(overrides).length > 0) || (reset_overrides && reset_overrides.length > 0)) &&
  new Set(changes.map(change => `${change.page_index}:${change.field_id}`)).size === changes.length)

const batchResultChangeSchema = z.object({
  page_index: pageIndexSchema, field_id: fieldIdSchema,
  label: z.string().max(256), kind: z.enum(['text', 'checkbox', 'choice', 'radio', 'date', 'signature']),
  rect: rectSchema, before: formValueSchema, after: formValueSchema
}).refine(({ kind, before, after }) => typeof before === typeof after &&
  (kind !== 'checkbox') === (typeof before === 'string'))

export const formBatchPreviewSchema = z.object({
  source_sha256: shaSchema, page_count: pageCountSchema,
  preview_id: z.string().min(1).max(256),
  changes: z.array(batchResultChangeSchema).max(24),
  preview_field_id: fieldIdSchema.optional(),
  before_png: pngSchema.optional(), after_png: pngSchema.optional(),
  recalculated: z.array(formRecalculatedFieldSchema).optional()
})

export const formBatchApplySchema = formBatchPreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: shaSchema
})

export const formCalcPreviewSchema = z.object({
  source_sha256: shaSchema,
  page_count: pageCountSchema,
  order: z.array(z.string().max(120)),
  recalculated: z.array(formRecalculatedFieldSchema)
})
