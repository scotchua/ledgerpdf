/** Public, text-only form-copy results. Engine render bytes and source paths
 * are deliberately omitted at the MCP boundary. */
import { z } from 'zod'
import { FORM_TEXT_LIMIT } from '../shared/form-copy'

export const formShaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
export const formPageNumberSchema = z.number().int().min(1).max(1_000_000)
export const formFieldIdSchema = z.string().min(1).max(256)
export const formValueSchema = z.union([z.string().max(FORM_TEXT_LIMIT), z.boolean()])
export const formBatchChangesSchema = z.array(z.object({
  pageNumber: formPageNumberSchema,
  fieldId: formFieldIdSchema,
  value: formValueSchema
})).min(1).max(24).superRefine((changes, context) => {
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

const fieldSchema = z.object({
  id: formFieldIdSchema,
  label: z.string().max(256),
  kind: z.enum(['text', 'checkbox']),
  value: formValueSchema,
  rect: rectSchema
}).superRefine((field, context) => {
  if ((field.kind === 'text' && typeof field.value !== 'string') ||
      (field.kind === 'checkbox' && typeof field.value !== 'boolean')) {
    context.addIssue({ code: 'custom', message: 'form field value does not match its kind' })
  }
})

export const formFieldsSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  page_index: z.number().int().min(0),
  field_count: z.number().int().min(0).max(500),
  fields: z.array(fieldSchema).max(500)
}).refine((result) => result.field_count === result.fields.length)

export function publicFormFields(value: unknown): unknown {
  const result = formFieldsSchema.parse(value)
  return { ...result, pageNumber: result.page_index + 1 }
}

// Preview and apply are validated separately once the engine has produced a
// concrete result. These schemas whitelist only field metadata and hashes.
export const formPreviewSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  page_index: z.number().int().min(0),
  field_id: formFieldIdSchema,
  before: formValueSchema,
  after: formValueSchema,
  rect: rectSchema,
  preview_id: z.string().min(1).max(256)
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
  kind: z.enum(['text', 'checkbox']),
  rect: rectSchema,
  before: formValueSchema,
  after: formValueSchema
}).superRefine((change, context) => {
  if ((change.kind === 'text' && (typeof change.before !== 'string' || typeof change.after !== 'string')) ||
      (change.kind === 'checkbox' && (typeof change.before !== 'boolean' || typeof change.after !== 'boolean'))) {
    context.addIssue({ code: 'custom', message: 'form field value does not match its kind' })
  }
})

export const formBatchPreviewSchema = z.object({
  source_sha256: formShaSchema,
  page_count: z.number().int().min(1),
  preview_id: z.string().min(1).max(256),
  changes: z.array(formBatchChangeSchema).min(1).max(24)
})

export const formBatchApplySchema = formBatchPreviewSchema.extend({
  output_path: z.string(),
  output_sha256: formShaSchema
})

export function formBatchMatchesRequest(
  result: z.infer<typeof formBatchPreviewSchema>,
  changes: z.infer<typeof formBatchChangesSchema>
): boolean {
  return result.changes.length === changes.length && result.changes.every((change, index) =>
    change.page_index === changes[index].pageNumber - 1 &&
    change.field_id === changes[index].fieldId && change.after === changes[index].value &&
    change.page_index < result.page_count)
}

export function publicFormBatchPreview(value: unknown): unknown {
  const result = formBatchPreviewSchema.parse(value)
  return { source_sha256: result.source_sha256, page_count: result.page_count,
    preview_id: result.preview_id, changes: result.changes.map((change) => ({
      pageNumber: change.page_index + 1, fieldId: change.field_id,
      label: change.label, kind: change.kind, rect: change.rect,
      before: change.before, after: change.after
    })) }
}

export function publicFormBatchApply(value: unknown): unknown {
  const result = formBatchApplySchema.parse(value)
  return { ...(publicFormBatchPreview(result) as object),
    output_path: result.output_path, output_sha256: result.output_sha256 }
}

const FORM_ERRORS = new Set([
  'FORM_UNSAFE_DOCUMENT', 'FORM_PROTECTED_FIELD', 'FORM_UNSUPPORTED_FIELD',
  'FORM_SOURCE_CHANGED', 'FORM_INVALID_VALUE', 'FORM_OUTPUT_EXISTS', 'FORM_RENDER_MISMATCH'
])

export function safeFormError(value: unknown): string {
  const message = typeof value === 'string' ? value : ''
  const code = message.match(/\bFORM_[A-Z_]+\b/)?.[0]
  return code && FORM_ERRORS.has(code) ? code : 'FORM_OPERATION_REFUSED'
}
