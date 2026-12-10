/** Scalar-only agent boundary for the shared native sticky-note contract. */
import { z } from 'zod'
import { NATIVE_NOTE_AUTHOR_MAX, NATIVE_NOTE_CONTENTS_MAX, NATIVE_NOTE_MAX_PAGES,
  nativeNoteApplySchema, nativeNoteInfoSchema, nativeNotePreviewSchema,
  validNoteAuthor, validNoteContents } from '../shared/native-note'
export { nativeNoteApplySchema as noteApplySchema, nativeNoteInfoSchema as noteInfoSchema,
  nativeNotePreviewSchema as notePreviewSchema, visibleNoteAuthor } from '../shared/native-note'

export const noteShaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
export const notePageNumberSchema = z.number().int().min(1).max(NATIVE_NOTE_MAX_PAGES)
export const noteCoordinateSchema = z.number().finite().min(0).max(1)
export const noteAuthorSchema = z.string().max(NATIVE_NOTE_AUTHOR_MAX * 4).refine(validNoteAuthor, {
  message: `author must be 1 to ${NATIVE_NOTE_AUTHOR_MAX} characters without control characters`
})
export const noteContentsSchema = z.string().max(NATIVE_NOTE_CONTENTS_MAX * 4).refine(validNoteContents, {
  message: `contents must be 1 to ${NATIVE_NOTE_CONTENTS_MAX} characters without control characters`
})

const NOTE_ERRORS = new Set([
  'NOTE_UNSUPPORTED_PDF', 'NOTE_INVALID_PLACEMENT', 'NOTE_INVALID_TEXT', 'NOTE_SOURCE_CHANGED',
  'NOTE_OUTPUT_EXISTS', 'NOTE_VERIFY_FAILED', 'NOTE_WRITE_FAILED', 'NOTE_OPERATION_REFUSED'
])

/** Only a fixed code may leave: engine and parser errors can name files or quote the document. */
export function safeNoteError(error: unknown): string {
  const message = typeof error === 'string' ? error : error instanceof Error ? error.message : ''
  const code = message.match(/^(?:NoteRefusal: )?(NOTE_[A-Z_]+)\b/)?.[1]
  return code && NOTE_ERRORS.has(code) ? code : 'NOTE_OPERATION_REFUSED'
}

/** Shared schemas validate bounds and geometry; these branches omit the page images. */
export function publicNoteResult(raw: unknown, mode: 'info' | 'preview' | 'apply'): object {
  let result: Record<string, unknown>
  if (mode === 'info') {
    const { before_png: _before, ...fields } = nativeNoteInfoSchema.parse(raw)
    result = fields
  } else if (mode === 'preview') {
    const { before_png: _before, after_png: _after, ...fields } = nativeNotePreviewSchema.parse(raw)
    result = fields
  } else {
    const { before_png: _before, after_png: _after, ...fields } = nativeNoteApplySchema.parse(raw)
    result = fields
  }
  return { ...result, pageNumber: (result.page_index as number) + 1,
    ...(mode === 'info' ? {} : {
      textTrust: 'The note text and author are the caller’s words, saved as an ordinary PDF comment.',
      placementNotice: 'The selected point is the note center; a note near an edge is moved inward and reported as clamped.'
    }),
    noteNotice: 'An ordinary PDF sticky note in a new copy. It is not a LedgerPDF review mark and is listed by binder_comments once the copy is added to a binder.' }
}
