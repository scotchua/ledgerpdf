import { z } from 'zod'

export const documentPropertiesSha = z.string().length(64).regex(/^[0-9a-f]{64}$/)
const fields = ['title', 'language'] as const
const changedFields = z.array(z.enum(fields)).min(1).max(2).refine(items =>
  items.length === 1 || (items[0] === 'title' && items[1] === 'language'))
const digestAndCount = {
  source_sha256: documentPropertiesSha,
  page_count: z.number().int().min(1).max(10_000),
}
const safeText = (value: string) => !/[\uFFFD\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(value)
const requestedTitle = z.string().min(1).max(512).refine(value =>
  [...value].length <= 256 && value === value.trim() && safeText(value))
const requestedLanguage = z.string().max(20).regex(/^[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-[A-Z]{2}|-[0-9]{3})?$/)
const currentValue = z.string().max(512).refine(value => [...value].length <= 256 && safeText(value)).nullable()

export const documentPropertiesChangesSchema = z.object({
  title: requestedTitle.optional(),
  language: requestedLanguage.optional(),
}).strict().refine(change => change.title !== undefined || change.language !== undefined)

export const documentPropertiesInfoSchema = z.object({
  ...digestAndCount, title: currentValue, language: currentValue, display_doc_title: z.boolean().nullable(),
}).strict()
export const documentPropertiesPreviewSchema = z.object({
  ...digestAndCount, changed_fields: changedFields, preview_sha256: documentPropertiesSha,
  display_doc_title: z.boolean().nullable(),
}).strict()
export const documentPropertiesApplySchema = z.object({
  ...digestAndCount, output_sha256: documentPropertiesSha, changed_fields: changedFields,
}).strict()

export type DocumentPropertiesChanges = z.infer<typeof documentPropertiesChangesSchema>
export type DocumentPropertiesInfo = z.infer<typeof documentPropertiesInfoSchema>
export type DocumentPropertiesPreview = z.infer<typeof documentPropertiesPreviewSchema>
export interface DocumentPropertiesSelection { sourceId: string; name: string; info: DocumentPropertiesInfo }
export interface DocumentPropertiesSaved { name: string; sha256: string; cleanupIncomplete?: true }

export function expectedPropertyChanges(info: DocumentPropertiesInfo, changes: DocumentPropertiesChanges) {
  return fields.filter(field => changes[field] !== undefined && changes[field] !== info[field])
}

/** Present only messages we control across a native, Electron or agent boundary. */
export function documentPropertiesErrorCode(reason: unknown): string {
  const message = reason instanceof Error ? reason.message : typeof reason === 'string' ? reason : ''
  const code = message.match(/\bDOC_PROPERTIES_[A-Z_]+\b/)?.[0]
  return code && Object.hasOwn(documentPropertiesMessages, code) ? code : 'DOC_PROPERTIES_REFUSED'
}

const documentPropertiesMessages: Record<string, string> = {
  DOC_PROPERTIES_UNSUPPORTED_PDF: 'This PDF has features this editor cannot preserve. Choose an ordinary standalone PDF.',
  DOC_PROPERTIES_INVALID_VALUE: 'Enter a title or a supported language tag such as en-US.',
  DOC_PROPERTIES_NO_CHANGE: 'Change at least one property before previewing.',
  DOC_PROPERTIES_SOURCE_CHANGED: 'The source changed or was closed. Choose it again.',
  DOC_PROPERTIES_PREVIEW_CHANGED: 'The proposed changes have changed. Preview them again.',
  DOC_PROPERTIES_OUTPUT_EXISTS: 'That filename is already in use. Choose a new PDF filename.',
  DOC_PROPERTIES_VERIFY_FAILED: 'LedgerPDF could not verify the prepared copy.',
  DOC_PROPERTIES_WRITE_FAILED: 'LedgerPDF could not save the new copy. Check the destination folder.',
  DOC_PROPERTIES_REFUSED: 'LedgerPDF could not complete this operation.',
}

export function documentPropertiesErrorMessage(reason: unknown): string {
  return documentPropertiesMessages[documentPropertiesErrorCode(reason)]
}
