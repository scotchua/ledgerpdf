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

/**
 * Verify that every requested override and reset was applied exactly. When an
 * independently listed `metaByName` map is supplied it is authoritative: unknown,
 * non-calculated, non-text or override-locked targets fail, and each reply row must
 * echo the listed field id and original stored value.
 */
export function verifyOverrideReplies(
  recalculated: readonly z.infer<typeof formRecalculatedFieldSchema>[] | undefined,
  overrides: Readonly<Record<string, string>> | undefined,
  resetOverrides: readonly string[] | undefined,
  metaByName?: ReadonlyMap<string, FormCopyField>
): boolean {
  if (!overrides && !resetOverrides) return true
  const byName = new Map<string, z.infer<typeof formRecalculatedFieldSchema>>()
  for (const row of recalculated ?? []) {
    if (byName.has(row.name)) return false
    byName.set(row.name, row)
  }
  const resetSet = new Set(resetOverrides ?? [])
  const listedTarget = (name: string, row: z.infer<typeof formRecalculatedFieldSchema>, isOverride: boolean): boolean => {
    if (!metaByName) return true
    const meta = metaByName.get(name)
    if (!meta || (meta.name !== undefined && meta.name !== name)) return false
    if (meta.kind !== 'text' || !meta.calculation) return false
    if (isOverride && meta.allow_override === false) return false
    return row.field_id === meta.id && row.before === meta.value
  }
  for (const [name, requested] of Object.entries(overrides ?? {})) {
    if (resetSet.has(name)) return false
    const row = byName.get(name)
    if (!row || row.overridden !== true || !listedTarget(name, row, true)) return false
    const format = metaByName?.get(name)?.format
    if (!valuesMatchFormRequest('text', requested, row.after, { format })) return false
  }
  for (const name of resetSet) {
    const row = byName.get(name)
    if (!row || row.overridden !== false || !listedTarget(name, row, false)) return false
    if (row.after !== row.calculated_value) return false
  }
  return true
}

export function formBatchMatchesRequest(
  result: z.infer<typeof formBatchPreviewSchema>,
  changes: z.infer<typeof formBatchChangesSchema>,
  options?: {
    overrides?: Readonly<Record<string, string>>
    resetOverrides?: readonly string[]
    metaById?: ReadonlyMap<string, FormCopyField>
    metaByName?: ReadonlyMap<string, FormCopyField>
  }
): boolean {
  const hasOverrideOps = Boolean(
    (options?.overrides && Object.keys(options.overrides).length > 0) ||
    (options?.resetOverrides && options.resetOverrides.length > 0)
  )
  if (changes.length === 0 && !hasOverrideOps) return false
  if (result.changes.length !== changes.length) return false
  const changesOk = result.changes.every((change, index) => {
    const req = changes[index]
    if (change.page_index !== req.pageNumber - 1 || change.field_id !== req.fieldId ||
        change.page_index >= result.page_count) return false
    const meta = options?.metaById?.get(req.fieldId)
    if (options?.metaById && !meta) return false
    // The reply's own format/date_format claims are never authoritative.
    if (!meta) return valuesMatchFormRequest(change.kind, req.value, change.after)
    if (meta.id !== req.fieldId || change.kind !== meta.kind || change.label !== meta.label) return false
    if (change.rect.some((v, idx) => Math.abs(v - meta.rect[idx]) > 1e-6)) return false
    if (change.before !== meta.value) return false
    if (!sameFormatSpec(change.format, meta.format) || change.date_format !== meta.date_format) return false
    if (meta.kind === 'choice' && !(meta.options ?? []).some(option => option.value === req.value)) return false
    return valuesMatchFormRequest(meta.kind, req.value, change.after, {
      format: meta.format,
      date_format: meta.date_format
    })
  })
  if (!changesOk) return false
  return verifyOverrideReplies(result.recalculated, options?.overrides, options?.resetOverrides, options?.metaByName)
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
