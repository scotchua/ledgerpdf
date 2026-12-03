/** Explicitly shaped edit-copy results for the MCP text boundary.
 * The engine may include preview PNGs; those bytes stay out of tool text.
 */
import { z } from 'zod'
import { fontDetailsMatch, REPLACEMENT_FONTS, type EditFontStrategy } from '../shared/edit-copy'

export const sha256Schema = z.string().regex(/^[a-f0-9]{64}$/i)
export const pageNumberSchema = z.number().int().min(1).max(1_000_000)
export const editCopyIdSchema = z.string().min(1).max(256)
export const editCopyOperationSchema = z.enum(['replace', 'remove'])
export const editFontStrategySchema = z.literal('substitute-vera')
const fontFields = {
  fontStrategy: editFontStrategySchema.optional(),
  sourceFont: z.string().max(104).optional(),
  replacementFont: z.enum(REPLACEMENT_FONTS).optional()
}
function fontNotice(font?: (typeof REPLACEMENT_FONTS)[number]): { appearanceNotice?: string } {
  return font ? { appearanceNotice: `This edit uses ${font} in place of the original embedded font. Letter shapes, weight and spacing may change.` } : {}
}
const rectSchema = z.tuple([z.number(), z.number(), z.number(), z.number()])
  .refine(([left, top, right, bottom]) =>
    left >= 0 && top >= 0 && right <= 1 && bottom <= 1 && left < right && top < bottom)

const targetSchema = z.object({
  ...fontFields,
  id: editCopyIdSchema,
  text: z.string(),
  row: z.string().optional(),
  rect: rectSchema
})

export const targetsSchema = z.object({
  sha256: sha256Schema,
  parentSha256: sha256Schema.optional(),
  pageCount: z.number().int().min(1),
  pageIndex: z.number().int().min(0),
  targetCount: z.number().int().min(0),
  capped: z.boolean(),
  nextOffset: z.number().int().min(0).nullable().optional(),
  targets: z.array(targetSchema)
})

export const previewSchema = z.object({
  ...fontFields,
  sha256: sha256Schema,
  pageIndex: z.number().int().min(0),
  targetId: editCopyIdSchema,
  before: z.string(),
  after: z.string(),
  rect: rectSchema,
  previewId: editCopyIdSchema,
  affectedLinks: z.number().int().min(0)
})

export const applySchema = z.object({
  ...fontFields,
  sha256: sha256Schema,
  outputSha256: sha256Schema,
  output: z.string(),
  before: z.string(),
  after: z.string(),
  rect: rectSchema,
  pageIndex: z.number().int().min(0),
  targetId: editCopyIdSchema,
  previewId: editCopyIdSchema,
  affectedLinks: z.number().int().min(0)
})

export const restoreSchema = z.object({
  output: z.string(),
  outputSha256: sha256Schema,
  parentSha256: sha256Schema
})

export const EDIT_COPY_CLEANUP_WARNING =
  'The new PDF was created, but a private temporary copy could not be removed automatically.'
export const EDIT_COPY_REMOVAL_NOTICE =
  'Visible text removal is not confidential redaction. Removed words remain in the PDF edit history and original source.'

export function editCopySuccess(result: unknown, cleaned: boolean): {
  ok: true; result: unknown; warning?: string
} {
  return { ok: true, result, ...(cleaned ? {} : { warning: EDIT_COPY_CLEANUP_WARNING }) }
}

export function publicTargets(value: unknown, strategy?: EditFontStrategy) {
  const result = targetsSchema.parse(value)
  if (!result.targets.every(target => (!target.fontStrategy || strategy === target.fontStrategy) &&
      fontDetailsMatch(target, target.fontStrategy)))
    throw new Error('The listed targets do not match the requested font choice.')
  return { ...result, pageNumber: result.pageIndex + 1,
    targets: result.targets.map((target) => ({ ...target,
      ...fontNotice(target.replacementFont),
      center: { nx: (target.rect[0] + target.rect[2]) / 2,
        ny: (target.rect[1] + target.rect[3]) / 2 } })) }
}

export function publicPreview(value: unknown, strategy?: EditFontStrategy) {
  const result = previewSchema.parse(value)
  if (!fontDetailsMatch(result, strategy)) throw new Error('The edit does not match the requested font choice.')
  const operation = result.after === '' ? 'remove' : 'replace'
  return { ...result, pageNumber: result.pageIndex + 1, operation,
    ...fontNotice(result.replacementFont),
    ...(operation === 'remove' ? { removalNotice: EDIT_COPY_REMOVAL_NOTICE } : {}) }
}

export function publicApply(value: unknown, strategy?: EditFontStrategy) {
  const result = applySchema.parse(value)
  if (!fontDetailsMatch(result, strategy)) throw new Error('The edit does not match the requested font choice.')
  const operation = result.after === '' ? 'remove' : 'replace'
  return { ...result, pageNumber: result.pageIndex + 1, operation,
    ...fontNotice(result.replacementFont),
    ...(operation === 'remove' ? { removalNotice: EDIT_COPY_REMOVAL_NOTICE } : {}) }
}
