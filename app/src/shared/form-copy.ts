import { z } from 'zod'
import type { FormCalculationSpec, FormDateFormat, FormFormatSpec } from './form-author'
import { formCalculationSpecSchema, formDateFormatSchema, formFormatSpecSchema,
  formOverridesRecordSchema, formResetOverridesArraySchema } from './form-author'

export const FORM_TEXT_LIMIT = 256
export type FormCopyRect = [number, number, number, number]
export type FormCopyFieldKind = 'text' | 'checkbox' | 'choice' | 'radio' | 'date' | 'signature'

export interface FormValueMatchMeta {
  preserve_input_precision?: boolean
  format?: FormFormatSpec
  date_format?: FormDateFormat
}

const MAX_INPUT_FRAC = 12
const SCALE_FRAC = 14
const TEN_14 = 10n ** BigInt(SCALE_FRAC)
const MAX_MAG_SCALED = 10_000_000_000_000_000_000n * TEN_14

const EN_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const
const MONTH_IDX: Record<string, number> = Object.fromEntries(EN_MONTHS.map((m, i) => [m, i + 1]))

function isValidYmd(y: number, m: number, d: number): boolean {
  if (y < 1900 || y > 2199 || m < 1 || m > 12 || d < 1) return false
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0)
  const mdays = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
  return d <= mdays[m - 1]
}

function parseStrictDate(raw: string, fmt: FormDateFormat): [number, number, number] | null {
  const text = raw.trim()
  if (!text) return null
  const tryFormats: FormDateFormat[] = fmt === 'YYYY-MM-DD' ? ['YYYY-MM-DD'] : [fmt, 'YYYY-MM-DD']
  for (const candidate of tryFormats) {
    if (candidate === 'YYYY-MM-DD') {
      const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text)
      if (m) {
        const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3])
        if (isValidYmd(y, mo, d)) return [y, mo, d]
      }
    } else if (candidate === 'MM/DD/YYYY' || candidate === 'DD/MM/YYYY') {
      const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(text)
      if (m) {
        const a = Number(m[1]), b = Number(m[2]), y = Number(m[3])
        const mo = candidate === 'MM/DD/YYYY' ? a : b
        const d = candidate === 'MM/DD/YYYY' ? b : a
        if (isValidYmd(y, mo, d)) return [y, mo, d]
      }
    } else if (candidate === 'MMM DD, YYYY') {
      const m = /^([A-Z][a-z]{2}) (\d{2}), (\d{4})$/.exec(text)
      if (m) {
        const mo = MONTH_IDX[m[1]] ?? 0
        const d = Number(m[2]), y = Number(m[3])
        if (isValidYmd(y, mo, d)) return [y, mo, d]
      }
    }
  }
  return null
}

function formatStrictDate([y, m, d]: [number, number, number], fmt: FormDateFormat): string {
  const yy = String(y).padStart(4, '0')
  const mm = String(m).padStart(2, '0')
  const dd = String(d).padStart(2, '0')
  if (fmt === 'YYYY-MM-DD') return `${yy}-${mm}-${dd}`
  if (fmt === 'MM/DD/YYYY') return `${mm}/${dd}/${yy}`
  if (fmt === 'DD/MM/YYYY') return `${dd}/${mm}/${yy}`
  return `${EN_MONTHS[m - 1]} ${dd}, ${yy}`
}

/**
 * Parse strict accounting numeric text into exact scaled BigInt (scaled by 10^14).
 * Never truncates significant fractional digits of percentages before rounding
 * (by shifting scale instead of dividing by 100n), never strips arbitrary prefixes,
 * and never uses JS binary floats.
 */
function parseExactScaledDecimal(raw: string, currencySymbol = '$'): bigint | null {
  let t = raw.trim()
  if (!t) return null
  let negative = false
  if (t.startsWith('(') && t.endsWith(')')) {
    const inner = t.slice(1, -1).trim()
    if (!inner) return null
    negative = true
    t = inner
  }
  let isPercent = false
  if (t.endsWith('%')) {
    isPercent = true
    t = t.slice(0, -1).trim()
  }
  if (t.startsWith('-')) {
    if (negative) return null
    negative = true
    t = t.slice(1).trim()
  } else if (t.startsWith('+')) {
    t = t.slice(1).trim()
  }
  if (t.endsWith('-')) {
    if (negative) return null
    negative = true
    t = t.slice(0, -1).trim()
  }
  const sym = currencySymbol.trim()
  for (const token of sym ? [sym, '$'] : ['$']) {
    if (token && t.startsWith(token)) {
      t = t.slice(token.length).trim()
      break
    }
  }
  if (t.startsWith('-')) {
    if (negative) return null
    negative = true
    t = t.slice(1).trim()
  }
  if (!t || /\s/.test(t)) return null
  if (t.includes(',')) {
    const dotIdx = t.indexOf('.')
    const mainPart = dotIdx >= 0 ? t.slice(0, dotIdx) : t
    const frac = dotIdx >= 0 ? t.slice(dotIdx + 1) : ''
    if (frac.includes(',')) return null
    const groups = mainPart.split(',')
    if (!/^\d{1,3}$/.test(groups[0]) || groups.slice(1).some(g => !/^\d{3}$/.test(g))) return null
    t = groups.join('') + (dotIdx >= 0 ? '.' + frac : '')
  }
  if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(t)) return null
  const [intPart = '0', fracPart = ''] = t.split('.')
  if (fracPart.length > MAX_INPUT_FRAC) return null
  // Store all values scaled by 10^14: for percent strings (already x100 relative to unit),
  // pad to 12 fractional digits instead of dividing by 100n so zero digits are truncated.
  const padFrac = isPercent ? SCALE_FRAC - 2 : SCALE_FRAC
  const digits = (intPart || '0') + fracPart.padEnd(padFrac, '0')
  let scaled = BigInt(digits)
  if (negative) scaled = -scaled
  if (scaled >= MAX_MAG_SCALED || scaled <= -MAX_MAG_SCALED) return null
  return scaled
}

function divideAndRound(absNum: bigint, divisor: bigint, neg: boolean, mode: NonNullable<FormFormatSpec['rounding']>): bigint {
  const q = absNum / divisor
  const rem = absNum % divisor
  if (rem === 0n) return neg ? -q : q
  const twiceRem = rem * 2n
  let roundUp = false
  if (mode === 'half_up') roundUp = twiceRem >= divisor
  else if (mode === 'half_down') roundUp = twiceRem > divisor
  else if (mode === 'half_even') roundUp = twiceRem > divisor || (twiceRem === divisor && (q % 2n === 1n))
  else if (mode === 'floor') roundUp = neg
  else if (mode === 'ceiling') roundUp = !neg
  // truncate -> roundUp = false
  const mag = roundUp ? q + 1n : q
  return neg ? -mag : mag
}

function formatCanonicalScaledDecimal(scaled: bigint, fmt: FormFormatSpec, keepSign: boolean): string {
  const decimals = fmt.decimals ?? 2
  const rounding = fmt.rounding ?? 'half_up'
  const thousands = fmt.thousands_sep ?? true
  const negStyle = fmt.negative_style ?? 'minus'
  const curr = fmt.kind === 'currency' ? (fmt.currency_symbol ?? '$') : ''

  const displayScaled = fmt.kind === 'percent' ? scaled * 100n : scaled
  const divisor = 10n ** BigInt(SCALE_FRAC - decimals)
  const neg = displayScaled < 0n
  const roundedUnits = divideAndRound(neg ? -displayScaled : displayScaled, divisor, neg, rounding)
  // An exact negative operand can still paint a minus when it rounds to zero.
  const finalNeg = roundedUnits < 0n || (keepSign && neg && fmt.kind !== 'percent')
  const absUnits = finalNeg ? -roundedUnits : roundedUnits

  const tenDec = 10n ** BigInt(decimals)
  const intDigits = (absUnits / tenDec).toString()
  const fracDigits = decimals > 0 ? (absUnits % tenDec).toString().padStart(decimals, '0') : ''
  const intGrouped = thousands ? intDigits.replace(/\B(?=(\d{3})+(?!\d))/g, ',') : intDigits
  const numStr = decimals > 0 ? `${intGrouped}.${fracDigits}` : intGrouped
  const core = fmt.kind === 'currency' ? `${curr}${numStr}` : fmt.kind === 'percent' ? `${numStr}%` : numStr
  if (!finalNeg) return core
  if (negStyle === 'parens') return `(${core})`
  if (negStyle === 'trailing_minus') return `${core}-`
  return `-${core}`
}

/**
 * Exact, metadata-aware comparison between a requested edit and the engine's
 * returned value. Plain text, checkboxes, choices, radios and signatures require
 * strict identity equality; formatted dates and explicit numeric/currency/percent
 * fields compare strictly via canonical calendar dates and BigInt decimal formatting.
 */
export function valuesMatchFormRequest(
  kind: FormCopyFieldKind,
  requested: string | boolean,
  actual: string | boolean,
  meta?: FormValueMatchMeta
): boolean {
  if (typeof requested === 'boolean' || typeof actual === 'boolean') return requested === actual
  if (kind === 'date') {
    const df: FormDateFormat = meta?.date_format ?? 'YYYY-MM-DD'
    const parsedReq = parseStrictDate(requested, df)
    const parsedAct = parseStrictDate(actual, df)
    if (!parsedReq || !parsedAct) return false
    const canonical = formatStrictDate(parsedReq, df)
    return parsedReq[0] === parsedAct[0] && parsedReq[1] === parsedAct[1] && parsedReq[2] === parsedAct[2] &&
      actual === canonical
  }
  if (kind === 'text' && meta?.format && (meta.format.kind === 'number' || meta.format.kind === 'currency' || meta.format.kind === 'percent')) {
    // A cleared numeric box is blank. Do not let a zero or whitespace stand in for it.
    if (requested === '') return actual === ''
    const parsedReq = parseExactScaledDecimal(requested, meta.format.currency_symbol ?? '$')
    if (parsedReq === null) return false
    return actual === formatCanonicalScaledDecimal(parsedReq, meta.format, meta.preserve_input_precision === true)
  }
  return requested === actual
}

/** A native field and its visible widget positions on one physical page. */
export interface FormCopyField {
  id: string
  label: string
  kind: FormCopyFieldKind
  value: string | boolean
  /** Signed appearance from the validated PDF when the compatibility value is unsigned zero. */
  display_value?: string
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
  preserve_input_precision?: boolean
  overrides?: Record<string, string>
  reset_overrides?: string[]
}

export interface FormBatchResultChange {
  page_index: number
  field_id: string
  label: string
  kind: FormCopyField['kind']
  rect: FormCopyField['rect']
  display_before?: string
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
/**
 * Per-page radio option list uses `.min(1)` because LedgerPDF multi-page radio
 * groups split their child widgets by page during `form_fields(page_index)`.
 */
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

// Legacy form clients compare unsigned zero. Only admit an alternate painted
// sign when it is exactly the same zero in this field's number format.
function validSignedAppearance(kind: string, logical: string | boolean,
  display?: string, format?: FormFormatSpec): boolean {
  if (display === undefined) return true
  if (kind !== 'text' || !format || !['number', 'currency'].includes(format.kind) ||
      format.negative_style === 'trailing_minus') return false
  const zero = formatCanonicalScaledDecimal(0n, format, false)
  return logical === zero && display === (format.negative_style === 'parens' ? `(${zero})` : `-${zero}`)
}

const fieldBase = z.object({ id: fieldIdSchema, label: z.string().max(256), rect: rectSchema, display_value: z.string().max(FORM_TEXT_LIMIT).optional(), ...optionalMeta })

export const formCopyFieldSchema = z.discriminatedUnion('kind', [
  fieldBase.extend({ kind: z.literal('text'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('date'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('signature'), value: z.string().max(FORM_TEXT_LIMIT), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('checkbox'), value: z.boolean(), options: z.undefined().optional() }),
  fieldBase.extend({ kind: z.literal('choice'), value: z.string().max(FORM_TEXT_LIMIT), options: formChoiceOptionsSchema }),
  fieldBase.extend({ kind: z.literal('radio'), value: z.string().max(FORM_TEXT_LIMIT), options: formRadioOptionsSchema })
]).refine(field => {
  if (field.display_value !== undefined && (field.calculation ||
      !validSignedAppearance(field.kind, field.value, field.display_value, field.format))) return false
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
  preserve_input_precision: z.boolean().optional(),
  overrides: formOverridesRecordSchema.optional(),
  reset_overrides: formResetOverridesArraySchema.optional()
}).refine(({ changes, overrides, reset_overrides }) =>
  (changes.length >= 1 || (overrides && Object.keys(overrides).length > 0) || (reset_overrides && reset_overrides.length > 0)) &&
  new Set(changes.map(change => `${change.page_index}:${change.field_id}`)).size === changes.length &&
  (!overrides || !reset_overrides || !reset_overrides.some(name => Object.prototype.hasOwnProperty.call(overrides, name))))

export const formCalcPreviewPlanSchema = z.object({
  source_sha256: shaSchema,
  changes: z.array(batchChangeSchema).max(24),
  preview_field_id: fieldIdSchema.optional(),
  preserve_input_precision: z.boolean().optional(),
  overrides: formOverridesRecordSchema.optional(),
  reset_overrides: formResetOverridesArraySchema.optional()
}).refine(({ changes, overrides, reset_overrides }) =>
  new Set(changes.map(change => `${change.page_index}:${change.field_id}`)).size === changes.length &&
  (!overrides || !reset_overrides || !reset_overrides.some(name => Object.prototype.hasOwnProperty.call(overrides, name))))

const batchResultChangeSchema = z.object({
  page_index: pageIndexSchema, field_id: fieldIdSchema,
  label: z.string().max(256), kind: z.enum(['text', 'checkbox', 'choice', 'radio', 'date', 'signature']),
  rect: rectSchema, before: formValueSchema, after: formValueSchema,
  display_before: z.string().max(FORM_TEXT_LIMIT).optional(),
  format: formFormatSpecSchema.optional(),
  date_format: formDateFormatSchema.optional()
}).refine(({ kind, before, after, display_before, format }) =>
  validSignedAppearance(kind, before, display_before, format) && typeof before === typeof after &&
  (kind !== 'checkbox') === (typeof before === 'string'))

export const formBatchResultChangeSchema = batchResultChangeSchema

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

export const EMPTY_SIGNATURE_TEXT = 'Empty, place to sign'

/** How a field's value reads in lists and previews. */
export function fieldValueText(kind: FormCopyFieldKind, value: string | boolean,
  options?: FormCopyField['options']): string {
  if (kind === 'signature') return EMPTY_SIGNATURE_TEXT
  if (typeof value === 'boolean') return value ? 'Checked' : 'Unchecked'
  const label = options?.find(option => option.value === value)?.label
  return label && label !== value ? `${label} (${value})` : value || '(blank)'
}
