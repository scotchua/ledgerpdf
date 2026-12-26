/** Public, text-only form-copy & calculation results. Engine render bytes and
 * source paths are deliberately omitted at the MCP boundary. */
import { z } from 'zod'
import { formDateFormatSchema, formFormatSpecSchema, formOverridesRecordSchema,
  formResetOverridesArraySchema } from '../shared/form-author'
import type { FormCopyField } from '../shared/form-copy'
import { FORM_TEXT_LIMIT, formCalcPreviewSchema, formCopyFieldSchema,
  formRecalculatedFieldSchema, valuesMatchFormRequest } from '../shared/form-copy'

export const formShaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
export const formPageNumberSchema = z.number().int().min(1).max(1_000_000)
export const formFieldIdSchema = z.string().min(1).max(256)
export const formValueSchema = z.union([z.string().max(FORM_TEXT_LIMIT), z.boolean()])
export const formOverridesSchema = formOverridesRecordSchema.optional()
export const formResetOverridesSchema = formResetOverridesArraySchema.optional()
export const formPreserveInputPrecisionSchema = z.boolean().optional()
  .describe('Preserve exact typed number and currency operands in supported Acrobat calculation chains. Defaults to false. Use the same setting and exact input strings when applying a batch preview.')

export const formBatchChangesSchema = z.array(z.object({
  pageNumber: formPageNumberSchema,
  fieldId: formFieldIdSchema,
  value: formValueSchema
})).max(24).superRefine((changes, context) => {
  const seen = new Set<string>()
  for (const [index, change] of changes.entries()) {
    const key = `${change.pageNumber}\0${change.fieldId}`
    if (seen.has(key)) context.addIssue({ code: 'custom', path: [index], message: 'duplicate form field' })
    seen.add(key)
  }
})

const rectSchema = z.tuple([z.number().finite(), z.number().finite(),
  z.number().finite(), z.number().finite()])
  .refine(([x, y, w, h]) => x >= 0 && y >= 0 && w > 0 && h > 0 &&
    x + w <= 1.00001 && y + h <= 1.00001)

export const formFieldsSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  page_index: z.number().int().min(0),
  field_count: z.number().int().min(0).max(500),
  fields: z.array(formCopyFieldSchema).max(500)
}).refine((result) => result.field_count === result.fields.length)

export function publicFormFields(value: unknown): unknown {
  const result = formFieldsSchema.parse(value)
  return { ...result, pageNumber: result.page_index + 1 }
}

/** Key for listed metadata bound to one 1-based physical page and one opaque field id. */
export function formPageFieldKey(pageNumber: number, fieldId: string): string {
  return `${pageNumber}\0${fieldId}`
}

/**
 * Independently listed calculated-field expectations for one source document. Every
 * calculated row a fill or calculation reply returns must be in `expectedCalculated`,
 * and every name in it must be returned; `metaByName` holds the original stored values
 * and override state, and `pagesByName` the physical page each row must report.
 */
export interface FormCalcGuard {
  metaByName: ReadonlyMap<string, FormCopyField>
  pagesByName: ReadonlyMap<string, ReadonlySet<number>>
  expectedCalculated: ReadonlySet<string>
}

const formCalcManifestReplySchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  calculated_fields: z.array(z.object({
    page_index: z.number().int().min(0),
    field: formCopyFieldSchema
  })).max(500)
})

/**
 * Parse the opt-in `calculated_fields` manifest from one original form_fields listing.
 * A reply without the manifest (an engine that does not support it) is refused rather
 * than treated as a document with no calculated fields.
 */
export function parseFormCalcManifest(value: unknown, expectedSha: string, pageCount: number): FormCalcGuard {
  const parsed = formCalcManifestReplySchema.parse(value)
  if (parsed.source_sha256 !== expectedSha || parsed.page_count !== pageCount) throw new Error('FORM_SOURCE_CHANGED')
  const metaByName = new Map<string, FormCopyField>()
  const pagesByName = new Map<string, Set<number>>()
  const ids = new Set<string>()
  for (const entry of parsed.calculated_fields) {
    const field = entry.field
    if (!field.name || !field.calculation || typeof field.value !== 'string' ||
        entry.page_index >= pageCount || metaByName.has(field.name) || ids.has(field.id)) {
      throw new Error('FORM_SOURCE_CHANGED')
    }
    metaByName.set(field.name, field)
    pagesByName.set(field.name, new Set([entry.page_index]))
    ids.add(field.id)
  }
  return { metaByName, pagesByName, expectedCalculated: new Set(metaByName.keys()) }
}

export const formPreviewSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  page_index: z.number().int().min(0),
  field_id: formFieldIdSchema,
  before: formValueSchema,
  after: formValueSchema,
  rect: rectSchema,
  preview_id: z.string().min(1).max(256),
  recalculated: z.array(formRecalculatedFieldSchema).optional()
})

export const formApplySchema = formPreviewSchema.extend({
  output_path: z.string(),
  output_sha256: formShaSchema
})

export function publicFormPreview(value: unknown): unknown {
  const result = formPreviewSchema.parse(value)
  return { ...result, pageNumber: result.page_index + 1 }
}

export function publicFormApply(value: unknown): unknown {
  const result = formApplySchema.parse(value)
  return { ...result, pageNumber: result.page_index + 1 }
}

const formBatchChangeSchema = z.object({
  page_index: z.number().int().min(0),
  field_id: formFieldIdSchema,
  label: z.string().max(256),
  kind: z.enum(['text', 'checkbox', 'choice', 'radio', 'date']),
  rect: rectSchema,
  before: formValueSchema,
  after: formValueSchema,
  format: formFormatSpecSchema.optional(),
  date_format: formDateFormatSchema.optional()
}).superRefine((change, context) => {
  if (((change.kind !== 'checkbox') && (typeof change.before !== 'string' || typeof change.after !== 'string')) ||
      (change.kind === 'checkbox' && (typeof change.before !== 'boolean' || typeof change.after !== 'boolean'))) {
    context.addIssue({ code: 'custom', message: 'form field value does not match its kind' })
  }
})

export const formBatchPreviewSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  preview_id: z.string().min(1).max(256),
  changes: z.array(formBatchChangeSchema).max(24),
  recalculated: z.array(formRecalculatedFieldSchema).optional()
})

export const formBatchApplySchema = formBatchPreviewSchema.extend({
  output_path: z.string(),
  output_sha256: formShaSchema
})

/** Exact comparison of two flat format specs; absent and present never match. */
function sameFormatSpec(left: unknown, right: unknown): boolean {
  if (left === undefined || right === undefined) return left === right
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object' ||
      Array.isArray(left) || Array.isArray(right)) return false
  const a = left as Record<string, unknown>
  const b = right as Record<string, unknown>
  const aKeys = Object.keys(a).filter(key => a[key] !== undefined).sort()
  const bKeys = Object.keys(b).filter(key => b[key] !== undefined).sort()
  return aKeys.length === bKeys.length && aKeys.every((key, index) => key === bKeys[index] && a[key] === b[key])
}

type FormRecalculatedRow = z.infer<typeof formRecalculatedFieldSchema>

/**
 * Verify every returned recalculated row, not only requested override/reset targets.
 * Rows must have unique names and field ids. A requested override must be flagged and
 * echo the requested value; a reset must be unflagged and show its calculated value.
 * Any other row may be flagged only to preserve an already saved, unlocked override
 * (echoing the stored value); otherwise it must show its calculated value, and a saved
 * override may not be silently dropped. When an independently listed `metaByName` map is
 * supplied it is authoritative: every row must name a listed calculated text field and
 * echo its field id and stored value. When `pagesByName` is supplied, each row's page must
 * be one of the pages where that field was independently listed. When `expectedCalculated`
 * is supplied, the returned names must be exactly that set: an omitted row, or an omitted
 * `recalculated` array, is refused, and both metadata maps become mandatory.
 */
export function verifyOverrideReplies(
  recalculated: readonly FormRecalculatedRow[] | undefined,
  overrides: Readonly<Record<string, string>> | undefined,
  resetOverrides: readonly string[] | undefined,
  metaByName?: ReadonlyMap<string, FormCopyField>,
  pagesByName?: ReadonlyMap<string, ReadonlySet<number>>,
  expectedCalculated?: ReadonlySet<string>
): boolean {
  const requested = overrides ?? {}
  const isRequested = (name: string): boolean => Object.prototype.hasOwnProperty.call(requested, name)
  const resetSet = new Set(resetOverrides ?? [])
  const byName = new Map<string, FormRecalculatedRow>()
  const ids = new Set<string>()
  for (const row of recalculated ?? []) {
    if (byName.has(row.name) || ids.has(row.field_id)) return false
    byName.set(row.name, row)
    ids.add(row.field_id)
  }
  if (expectedCalculated) {
    if (!metaByName || !pagesByName || byName.size !== expectedCalculated.size) return false
    for (const name of expectedCalculated) {
      if (!byName.has(name)) return false
    }
  }
  for (const name of Object.keys(requested)) {
    if (resetSet.has(name) || !byName.has(name)) return false
  }
  for (const name of resetSet) {
    if (!byName.has(name)) return false
  }
  for (const row of byName.values()) {
    const meta = metaByName?.get(row.name)
    const stored = typeof meta?.value === 'string' ? meta.value : undefined
    if (metaByName) {
      if (!meta || stored === undefined || (meta.name !== undefined && meta.name !== row.name)) return false
      if (meta.kind !== 'text' || !meta.calculation) return false
      if (row.field_id !== meta.id || row.before !== stored) return false
      if (pagesByName && !pagesByName.get(row.name)?.has(row.page_index)) return false
    }
    const format = meta?.format
    if (isRequested(row.name)) {
      if (row.overridden !== true || meta?.allow_override === false) return false
      if (!valuesMatchFormRequest('text', requested[row.name], row.after, { format })) return false
    } else if (resetSet.has(row.name)) {
      if (row.overridden !== false || row.after !== row.calculated_value) return false
    } else if (row.overridden) {
      // Only an already saved, unlocked override may stay flagged without a request.
      if (!meta || stored === undefined || meta.overridden !== true || meta.allow_override === false) return false
      if (!valuesMatchFormRequest('text', stored, row.after, { format })) return false
    } else {
      if (row.after !== row.calculated_value) return false
      if (meta?.overridden === true && stored !== undefined && stored.trim() !== '') return false
    }
  }
  return true
}

/** A direct value change may never target a read-only, calculated or signature field. */
function isProtectedTarget(meta: FormCopyField): boolean {
  return meta.read_only === true || meta.calculation !== undefined || meta.kind === 'signature'
}

/** Rects are compared exactly: listing and fill replies report the same engine rounding. */
function sameRect(left: readonly number[], right: readonly number[]): boolean {
  return left.length === 4 && right.length === 4 && left.every((value, index) => value === right[index])
}

function isNumericFormat(meta: FormCopyField): boolean {
  const kind = meta.format?.kind
  return meta.kind === 'text' && (kind === 'number' || kind === 'currency' || kind === 'percent')
}

/**
 * Requested-vs-returned value check pinned to the original listed metadata (never the
 * reply's own claims). Mirrors the engine's clears: an empty numeric-formatted text value
 * and a blank date are stored as ''.
 */
function listedValueMatches(meta: FormCopyField, requested: string | boolean, actual: string | boolean): boolean {
  if ((meta.kind === 'checkbox') !== (typeof requested === 'boolean') || typeof actual !== typeof requested) return false
  if (typeof requested === 'string' &&
      ((isNumericFormat(meta) && requested === '') || (meta.kind === 'date' && requested.trim() === ''))) {
    return actual === ''
  }
  return valuesMatchFormRequest(meta.kind, requested, actual, {
    format: meta.format,
    date_format: meta.date_format
  })
}

export interface FormFillRequest {
  pageNumber: number
  fieldId: string
  value: string | boolean
}

/**
 * Single-field fill guard against independently listed metadata for the requested
 * physical page and field id: exact page, id, rect and original value, choice membership,
 * and the returned value normalized under the listed format. Every returned recalculated
 * row is verified, and the exact expected calculated set is required.
 */
export function formFillMatchesMeta(
  result: z.infer<typeof formPreviewSchema>,
  request: FormFillRequest,
  meta: FormCopyField | undefined,
  guard: FormCalcGuard | undefined
): boolean {
  if (!guard || !meta || isProtectedTarget(meta)) return false
  if (meta.id !== request.fieldId || result.field_id !== request.fieldId ||
      result.page_index !== request.pageNumber - 1 || result.page_index >= result.page_count) return false
  if (!sameRect(result.rect, meta.rect)) return false
  if (typeof result.before !== typeof meta.value || result.before !== meta.value) return false
  if (meta.kind === 'choice' && !(meta.options ?? []).some(option => option.value === request.value)) return false
  if (!listedValueMatches(meta, request.value, result.after)) return false
  return verifyOverrideReplies(result.recalculated, undefined, undefined,
    guard.metaByName, guard.pagesByName, guard.expectedCalculated)
}

/** Parse a raw engine calculation preview reply. */
export function parseFormCalcReply(value: unknown): z.infer<typeof formCalcPreviewSchema> {
  return formCalcPreviewSchema.parse(value)
}

/**
 * Calculation preview guard: the reply must return exactly the expected calculated set,
 * in its own reported dependency order, with every row verified against the original listing.
 */
export function formCalcMatchesRequest(
  result: z.infer<typeof formCalcPreviewSchema>,
  overrides: Readonly<Record<string, string>> | undefined,
  resetOverrides: readonly string[] | undefined,
  guard: FormCalcGuard | undefined
): boolean {
  if (!guard) return false
  const rows = result.recalculated
  if (result.order.length !== rows.length || rows.some((row, index) => row.name !== result.order[index])) return false
  return verifyOverrideReplies(rows, overrides, resetOverrides,
    guard.metaByName, guard.pagesByName, guard.expectedCalculated)
}

export function formBatchMatchesRequest(
  result: z.infer<typeof formBatchPreviewSchema>,
  changes: z.infer<typeof formBatchChangesSchema>,
  options?: {
    overrides?: Readonly<Record<string, string>>
    resetOverrides?: readonly string[]
    preserve_input_precision?: boolean
    /** Listed metadata keyed by formPageFieldKey(1-based physical page, field id). */
    metaByPageField?: ReadonlyMap<string, FormCopyField>
    metaByName?: ReadonlyMap<string, FormCopyField>
    pagesByName?: ReadonlyMap<string, ReadonlySet<number>>
    expectedCalculated?: ReadonlySet<string>
  }
): boolean {
  // Independent listing and the expected calculated set are mandatory; fail closed without them.
  const metaByPageField = options?.metaByPageField
  if (!metaByPageField || !options?.metaByName || !options.pagesByName || !options.expectedCalculated) return false
  const hasOverrideOps = Boolean(
    (options.overrides && Object.keys(options.overrides).length > 0) ||
    (options.resetOverrides && options.resetOverrides.length > 0)
  )
  if (changes.length === 0 && !hasOverrideOps) return false
  if (result.changes.length !== changes.length) return false
  const changesOk = result.changes.every((change, index) => {
    const req = changes[index]
    if (change.page_index !== req.pageNumber - 1 || change.field_id !== req.fieldId ||
        change.page_index >= result.page_count) return false
    // Bound to the requested physical page: a widget listed on another page never substitutes.
    const meta = metaByPageField.get(formPageFieldKey(req.pageNumber, req.fieldId))
    if (!meta) return false
    if (meta.id !== req.fieldId || isProtectedTarget(meta)) return false
    if (change.kind !== meta.kind || change.label !== meta.label) return false
    if (!sameRect(change.rect, meta.rect)) return false
    if (change.before !== meta.value) return false
    // The reply's own format/date_format claims are never authoritative.
    if (!sameFormatSpec(change.format, meta.format) || change.date_format !== meta.date_format) return false
    if (meta.kind === 'choice' && !(meta.options ?? []).some(option => option.value === req.value)) return false
    return valuesMatchFormRequest(meta.kind, req.value, change.after, {
      preserve_input_precision: options.preserve_input_precision,
      format: meta.format,
      date_format: meta.date_format
    })
  })
  if (!changesOk) return false
  return verifyOverrideReplies(result.recalculated, options.overrides, options.resetOverrides,
    options.metaByName, options.pagesByName, options.expectedCalculated)
}

export function publicFormBatchPreview(value: unknown): unknown {
  const result = formBatchPreviewSchema.parse(value)
  return { source_sha256: result.source_sha256, page_count: result.page_count,
    preview_id: result.preview_id, changes: result.changes.map((change) => ({
      pageNumber: change.page_index + 1, fieldId: change.field_id,
      label: change.label, kind: change.kind, rect: change.rect,
      before: change.before, after: change.after
    })),
    ...(result.recalculated ? { recalculated: result.recalculated } : {}) }
}

export function publicFormBatchApply(value: unknown): unknown {
  const result = formBatchApplySchema.parse(value)
  return { ...(publicFormBatchPreview(result) as object),
    output_path: result.output_path, output_sha256: result.output_sha256 }
}

export interface PublicFormCalcPreview {
  sourceSha256: string
  pageCount: number
  order: string[]
  recalculated: {
    name: string
    fieldId: string
    pageNumber: number
    before: string
    after: string
    calculatedValue: string
    overridden: boolean
    dependencies: string[]
    changed?: boolean
  }[]
}

export function publicFormCalcPreview(value: unknown): PublicFormCalcPreview {
  const parsed = formCalcPreviewSchema.parse(value)
  return {
    sourceSha256: parsed.source_sha256,
    pageCount: parsed.page_count,
    order: parsed.order,
    recalculated: parsed.recalculated.map((r) => ({
      name: r.name,
      fieldId: r.field_id,
      pageNumber: r.page_index + 1,
      before: r.before,
      after: r.after,
      calculatedValue: r.calculated_value,
      overridden: r.overridden,
      dependencies: r.dependencies,
      ...(r.changed !== undefined ? { changed: r.changed } : {})
    }))
  }
}

const FORM_ERRORS = new Set([
  'FORM_UNSAFE_DOCUMENT', 'FORM_PROTECTED_FIELD', 'FORM_UNSUPPORTED_FIELD', 'FORM_ACCESS_DENIED',
  'FORM_SOURCE_CHANGED', 'FORM_INVALID_VALUE', 'FORM_OUTPUT_EXISTS', 'FORM_WRITE_FAILED',
  'FORM_RENDER_MISMATCH', 'FORM_INVALID_DATE', 'FORM_CALC_CYCLE', 'FORM_CALC_UNKNOWN_REF',
  'FORM_CALC_DIV_ZERO', 'FORM_CALC_OVERFLOW', 'FORM_CALC_INVALID_INPUT', 'FORM_CALC_INVALID_SPEC'
])

export function safeFormError(value: unknown): string {
  const message = typeof value === 'string' ? value : ''
  const code = message.match(/\bFORM_[A-Z_]+\b/)?.[0]
  if (code && FORM_ERRORS.has(code)) return code
  if (/approved|outside|allowlist/i.test(message)) return 'FORM_ACCESS_DENIED'
  if (/already exists|overwrite|replace|same|differ from its source|EEXIST/i.test(message)) return 'FORM_OUTPUT_EXISTS'
  if (/EACCES|EROFS|EPERM|permission denied|read-only/i.test(message)) return 'FORM_WRITE_FAILED'
  if (/changed while|before publication/i.test(message)) return 'FORM_SOURCE_CHANGED'
  return 'FORM_OPERATION_REFUSED'
}
