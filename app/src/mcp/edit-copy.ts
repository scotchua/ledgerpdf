/** Explicitly shaped edit-copy results for the MCP text boundary.
 * The engine may include preview PNGs; those bytes stay out of tool text.
 */
import { z } from 'zod'
import {
  boundedWordOccurrence, fontDetailsMatch, originalDigitDetailsMatch, REPLACEMENT_FONTS, type EditFontStrategy
} from '../shared/edit-copy'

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
// Ordinary discovery's same-font option: replace-only, one final digit, no substitution.
const originalDigitFields = {
  originalFontDigit: z.literal(true).optional(),
  replaceOnly: z.boolean().optional(),
  replacementDigits: z.array(z.string().regex(/^[0-9]$/)).max(9).optional(),
  originalFont: z.string().max(104).optional()
}
// Ordinary discovery's other same-font option: replace-only, the final lowercase word (or, with wordStart and
// wordEnd, one bounded nonfinal lowercase word), no substitution.
const originalWordFields = {
  originalFontWord: z.literal(true).optional(),
  replacementLetters: z.record(z.string().regex(/^[a-z]$/), z.array(z.string().regex(/^[a-z]$/)).max(25)).optional(),
  // Fit-qualified width change: on a target, the proven letters of a different advance; on a preview or
  // saved result, only the flag.
  fitQualified: z.literal(true).optional(),
  fitLetters: z.record(z.string().regex(/^[a-z]$/), z.array(z.string().regex(/^[a-z]$/)).max(25)).optional(),
  // Length change: on a target, the letters the respelled word may use after its shared leading letters
  // and the word-length limits (a ceiling; the preview re-measures); on a preview or saved result, only the flag.
  lengthChange: z.object({
    letters: z.array(z.string().regex(/^[a-z]$/)).min(1).max(26),
    minLength: z.number().int().min(1).max(32),
    maxLength: z.number().int().min(1).max(32)
  }).optional(),
  lengthChanged: z.literal(true).optional(),
  // Initial capital: on a target of a fit-qualified line, the one proven capital the final word's first letter
  // may become; never on a preview or saved result.
  initialCapital: z.string().regex(/^[A-Z]$/).optional(),
  // Bounded word: zero-based offsets (wordEnd exclusive) of one nonfinal lowercase word in the full run text.
  // Present together or not at all; the replacement is still the whole run with only that word changed.
  wordStart: z.number().int().min(0).max(100_000).optional()
    .describe('Zero-based offset in the run text where the one editable word starts'),
  wordEnd: z.number().int().min(1).max(100_000).optional()
    .describe('Zero-based exclusive end offset of that word; the character there is a space')
}
export const ORIGINAL_DIGIT_NOTICE =
  'Original-font option: replace only this run’s final digit with a different digit the font already encodes at the same width. The replacement text is the whole run with just that digit changed. Remove, other characters and font substitution are unavailable for it.'
export const ORIGINAL_WORD_NOTICE =
  'Original-font option: replace only this run’s final lowercase word, with the same number of letters, using letters the font already embeds at exactly the same width. The replacement text is the whole run with just that word changed. Remove, other characters and font substitution are unavailable for it.'
export const ORIGINAL_WORD_FIT_NOTICE =
  'Original-font option with a width change: this line has a right neighbor with measured clear space, so the final lowercase word may also use embedded letters of a different width. The word and the rest of this run after the first changed letter then move by the font’s own advances. The preview re-measures the space to the neighbor and the page edge and refuses if it is too small or anything else lies in the way. The replacement text is the whole run with just that word changed. Remove, other characters and font substitution are unavailable for it.'
export const ORIGINAL_WORD_LENGTH_NOTICE =
  'Original-font option with a length change: this line has a right neighbor with measured clear space and its final lowercase word ends the run, so the word may also be respelled with a different number of letters, using embedded letters only (at least one letter, and none of the old word has to survive). The spacing before the word and the text before it stay exactly as they are. The preview re-measures the space to the neighbor and the page edge, and the saved page must show the new word at the font’s own advances; it refuses if anything is too close or in the way. The replacement text is the whole run with just that word changed. Remove, other characters and font substitution are unavailable for it.'
export const ORIGINAL_WORD_CAPITAL_NOTICE =
  'The first letter of the final word may also become the capital the font already embeds (only that letter, nothing else in the word). Preview checks the edited word for clearance from neighboring content and the page edge.'
export const ORIGINAL_WORD_BOUNDED_NOTICE =
  'Original-font option for one word inside this run: replace only the lowercase word at characters wordStart to wordEnd (zero-based, wordEnd exclusive) of the run text, letter for letter, using only the replacementLetters the font already embeds at exactly the same width. The replacement text is still the whole run: every character before and after that word, including the same word elsewhere in the run, stays exactly the same, and the word keeps its length and lowercase. Remove, other characters, capitals, length or width changes and font substitution are unavailable for it.'
function digitNotice(details: {
  originalFontDigit?: true, originalFontWord?: true, fitQualified?: true, lengthChange?: unknown, lengthChanged?: true,
  initialCapital?: string, wordStart?: number
}): { originalFontNotice?: string } {
  if (details.originalFontDigit) return { originalFontNotice: ORIGINAL_DIGIT_NOTICE }
  if (!details.originalFontWord) return {}
  if (details.wordStart !== undefined) return { originalFontNotice: ORIGINAL_WORD_BOUNDED_NOTICE }
  const base = details.lengthChange !== undefined || details.lengthChanged ? ORIGINAL_WORD_LENGTH_NOTICE
    : details.fitQualified ? ORIGINAL_WORD_FIT_NOTICE : ORIGINAL_WORD_NOTICE
  return { originalFontNotice: details.initialCapital !== undefined ? `${base} ${ORIGINAL_WORD_CAPITAL_NOTICE}` : base }
}
/** Names the exact word a bounded target means, so duplicate words in one run stay distinguishable. */
function boundedWord(text: string, details: { wordStart?: number, wordEnd?: number }): {
  editableWord?: { text: string, wordNumber: number, occurrence: number, occurrences: number }
} {
  if (details.wordStart === undefined || details.wordEnd === undefined) return {}
  const found = boundedWordOccurrence(text, details.wordStart, details.wordEnd)
  if (!found) throw new Error('The listed word bounds do not match the run text.')
  return { editableWord: { text: found.word, wordNumber: found.wordNumber, occurrence: found.occurrence,
    occurrences: found.occurrences } }
}
function fontNotice(font?: (typeof REPLACEMENT_FONTS)[number]): { appearanceNotice?: string } {
  return font ? { appearanceNotice: `This edit uses ${font} in place of the original embedded font. Letter shapes, weight and spacing may change.` } : {}
}
const rectSchema = z.tuple([z.number(), z.number(), z.number(), z.number()])
  .refine(([left, top, right, bottom]) =>
    left >= 0 && top >= 0 && right <= 1 && bottom <= 1 && left < right && top < bottom)

const targetSchema = z.object({
  ...fontFields,
  ...originalDigitFields,
  ...originalWordFields,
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
  ...originalDigitFields,
  ...originalWordFields,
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
  ...originalDigitFields,
  ...originalWordFields,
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
      fontDetailsMatch(target, target.fontStrategy) && originalDigitDetailsMatch(target, strategy)))
    throw new Error('The listed targets do not match the requested font choice.')
  return { ...result, pageNumber: result.pageIndex + 1,
    targets: result.targets.map((target) => ({ ...target,
      ...fontNotice(target.replacementFont),
      ...digitNotice(target),
      ...boundedWord(target.text, target),
      center: { nx: (target.rect[0] + target.rect[2]) / 2,
        ny: (target.rect[1] + target.rect[3]) / 2 } })) }
}

export function publicPreview(value: unknown, strategy?: EditFontStrategy) {
  const result = previewSchema.parse(value)
  if (!fontDetailsMatch(result, strategy) || !originalDigitDetailsMatch(result, strategy))
    throw new Error('The edit does not match the requested font choice.')
  const operation = result.after === '' ? 'remove' : 'replace'
  return { ...result, pageNumber: result.pageIndex + 1, operation,
    ...fontNotice(result.replacementFont),
    ...digitNotice(result),
    ...(operation === 'remove' ? { removalNotice: EDIT_COPY_REMOVAL_NOTICE } : {}) }
}

export function publicApply(value: unknown, strategy?: EditFontStrategy) {
  const result = applySchema.parse(value)
  if (!fontDetailsMatch(result, strategy) || !originalDigitDetailsMatch(result, strategy))
    throw new Error('The edit does not match the requested font choice.')
  const operation = result.after === '' ? 'remove' : 'replace'
  return { ...result, pageNumber: result.pageIndex + 1, operation,
    ...fontNotice(result.replacementFont),
    ...digitNotice(result),
    ...(operation === 'remove' ? { removalNotice: EDIT_COPY_REMOVAL_NOTICE } : {}) }
}
