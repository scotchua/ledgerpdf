export type EditFontStrategy = 'substitute-vera'
export const REPLACEMENT_FONTS = ['Bitstream Vera Sans', 'Bitstream Vera Sans Bold', 'Bitstream Vera Sans Oblique', 'Bitstream Vera Sans Bold Oblique'] as const

export interface EditFontDetails {
  fontStrategy?: EditFontStrategy
  sourceFont?: string
  replacementFont?: (typeof REPLACEMENT_FONTS)[number]
}

export function fontDetailsMatch(details: EditFontDetails, strategy?: EditFontStrategy): boolean {
  if (details.fontStrategy !== strategy) return false
  return strategy === undefined
    ? details.sourceFont === undefined && details.replacementFont === undefined
    : typeof details.sourceFont === 'string' && /^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(details.sourceFont) &&
      REPLACEMENT_FONTS.some(font => font === details.replacementFont)
}

/**
 * Ordinary discovery may flag a run whose font stays untouched and whose only
 * edit is its final ASCII digit becoming another digit the font already encodes
 * at the same width. It is not a substitution: no fontStrategy, sourceFont or
 * replacementFont, and no removal.
 */
export interface OriginalFontDigitDetails {
  originalFontDigit?: true
  replaceOnly?: boolean
  replacementDigits?: string[]
  originalFont?: string
}

/**
 * The run text a set of details describes: a target's `text`, or a preview or saved result's
 * `before` and `after`. Bounded word details are only checked against the text they carry.
 */
export interface OriginalFontWordContext {
  text?: string
  before?: string
  after?: string
}

export function originalDigitDetailsMatch(
  details: OriginalFontDigitDetails & OriginalFontWordDetails & OriginalFontWordContext, strategy?: EditFontStrategy
): boolean {
  if (details.originalFontWord !== undefined) return originalWordDetailsMatch(details, strategy)
  if (details.wordStart !== undefined || details.wordEnd !== undefined) return false
  if (details.originalFontDigit === undefined)
    return details.replacementDigits === undefined && details.replacementLetters === undefined &&
      details.fitQualified === undefined && details.fitLetters === undefined &&
      details.lengthChange === undefined && details.lengthChanged === undefined &&
      details.initialCapital === undefined && details.originalFont === undefined
  return strategy === undefined && details.originalFontDigit === true &&
    details.replacementLetters === undefined &&
    details.fitQualified === undefined && details.fitLetters === undefined &&
    details.lengthChange === undefined && details.lengthChanged === undefined &&
    details.initialCapital === undefined &&
    typeof details.originalFont === 'string' && /^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(details.originalFont) &&
    (details.replacementDigits === undefined ||
      (Array.isArray(details.replacementDigits) && details.replacementDigits.length <= 9 &&
        details.replacementDigits.every(digit => /^[0-9]$/.test(digit))))
}

/**
 * Ordinary discovery may also flag a run whose font stays untouched and whose only
 * edit is its final lowercase word (or, with `wordStart`/`wordEnd`, one bounded interior word)
 * respelled with letters the font already embeds at exactly the same advances. Not a substitution; replace-only, same letter count.
 * `replacementLetters` maps each letter of that word to the letters it may become at exactly
 * the same advance.
 *
 * A line with a disjoint right neighbor and measured clear space to it is also `fitQualified`:
 * `fitLetters` maps each word letter to proven letters of a different advance. Such a change
 * alters the word's width, so the engine re-proves the predicted positions, the clear space to
 * the neighbor and the page edge, and every untouched pixel at preview, and refuses otherwise.
 * A preview or saved result carries `fitQualified` (no `fitLetters`) only when the edit changed
 * the word's width. Lines without that evidence carry neither field.
 *
 * A fit-qualified line whose final word is wholly inside the run's last string may also carry
 * `lengthChange`: the word may be respelled with a different number of letters. Every letter after the
 * leading letters the old and new words share must be one of `letters` (each already embedded and
 * proven), so the whole word may be replaced when no leading letter survives. The new word has at least
 * `minLength` letters and never more than `maxLength`. `maxLength` is a ceiling; the preview re-measures
 * the real space and may refuse sooner.
 * A preview or saved result carries `lengthChanged` (and `fitQualified`) only when the letter count
 * changed.
 *
 * A fit-qualified line may also carry `initialCapital`: one capital letter the font provably embeds
 * exactly once, which the word's first letter may become (rate to Rate) with every other character
 * unchanged. It never appears in `replacementLetters`, `fitLetters` or `lengthChange`, so no other case
 * change, letter or length is implied by it. The engine re-proves the glyph, the width change and the
 * space around it at preview, and a result carries only `fitQualified`.
 *
 * A word target may instead carry `wordStart` and `wordEnd`: zero-based offsets (end exclusive) of one
 * interior word of 1 to 32 lowercase letters inside the full run text, which is nonblank printable ASCII
 * of at most 160 characters. The word has a space directly before it and directly after it, so it is
 * never the first or final word. Such a target has its own id and the rect of that word, but its
 * replacement is still the whole run. Only that word may change, letter for letter, to offered
 * `replacementLetters`; the length, every character before and after it (including the same word
 * elsewhere in the run) and its case stay exactly as they are, and at least one letter must change. It
 * never carries `fitQualified`, `fitLetters`, `lengthChange`, `lengthChanged` or `initialCapital`. A
 * preview or saved result of it carries both offsets. Without the bounds every rule above applies unchanged.
 */
export interface LengthChange {
  letters: string[]
  minLength: number
  maxLength: number
}

export interface OriginalFontWordDetails {
  originalFontWord?: true
  replacementLetters?: Record<string, string[]>
  fitQualified?: true
  fitLetters?: Record<string, string[]>
  lengthChange?: LengthChange
  lengthChanged?: true
  initialCapital?: string
  /** Zero-based offset of a bounded interior word in the run text; the character before it is a space. Always paired with `wordEnd`. */
  wordStart?: number
  /** Exclusive end offset of that word; the character there is a space. */
  wordEnd?: number
}

const PRINTABLE_ASCII = /^[\x20-\x7e]+$/
/** Longest run text, in characters, that may carry word bounds. */
export const BOUNDED_RUN_MAX_LENGTH = 160
/** Longest bounded word, in letters. */
export const BOUNDED_WORD_MAX_LENGTH = 32

/**
 * True only for sane bounds of one whole interior lowercase word: `text` is nonblank printable ASCII of
 * at most 160 characters; the bounds are integers with start before end; the word is 1 to 32 letters, all
 * `a`-`z`; a space sits directly before and directly after it; and visible non-whitespace text appears
 * somewhere before and somewhere after it (so never the first or final word, even with space padding).
 */
export function wordBoundsMatch(text: unknown, wordStart: unknown, wordEnd: unknown): boolean {
  if (typeof text !== 'string' || text.length > BOUNDED_RUN_MAX_LENGTH || !PRINTABLE_ASCII.test(text) ||
      text.trim() === '') return false
  if (!Number.isSafeInteger(wordStart) || !Number.isSafeInteger(wordEnd)) return false
  const start = wordStart as number
  const end = wordEnd as number
  if (start < 1 || end <= start || end - start > BOUNDED_WORD_MAX_LENGTH || end >= text.length) return false
  if (text[start - 1] !== ' ' || text[end] !== ' ') return false
  if (text.slice(0, start).trim() === '' || text.slice(end).trim() === '') return false
  return /^[a-z]+$/.test(text.slice(start, end))
}

/**
 * True only when `replacement` is `text` with just letters of the bounded word at
 * [`wordStart`, `wordEnd`) changed, each to a letter `letters` offers for it. Same length, every
 * other character identical, at least one letter changed. Invalid bounds or offers authorize nothing.
 */
export function isBoundedWordReplacement(
  text: string, letters: Readonly<Record<string, readonly string[]>> | undefined, replacement: string,
  wordStart: number, wordEnd: number
): boolean {
  if (!wordBoundsMatch(text, wordStart, wordEnd) || letters === undefined || !letterMapMatches(letters)) return false
  if (typeof replacement !== 'string' || replacement.length !== text.length || !PRINTABLE_ASCII.test(replacement)) return false
  let changed = false
  for (let index = 0; index < text.length; index++) {
    if (text[index] === replacement[index]) continue
    if (index < wordStart || index >= wordEnd) return false
    const offered = Object.prototype.hasOwnProperty.call(letters, text[index]) ? letters[text[index]] : undefined
    if (!offered?.includes(replacement[index])) return false
    changed = true
  }
  return changed
}

/**
 * The one check for a word target's replacement: bounded targets use only their bounds and same-advance
 * offers; targets without bounds keep the final-word rules (capital and length changes included).
 */
export function isOriginalWordReplacement(
  target: OriginalFontWordDetails & { text: string }, replacement: string
): boolean {
  if (target.wordStart !== undefined || target.wordEnd !== undefined) {
    if (target.wordStart === undefined || target.wordEnd === undefined || target.fitQualified !== undefined ||
        target.fitLetters !== undefined || target.lengthChange !== undefined || target.lengthChanged !== undefined ||
        target.initialCapital !== undefined) return false
    return isBoundedWordReplacement(target.text, target.replacementLetters, replacement, target.wordStart, target.wordEnd)
  }
  return isFinalWordReplacement(target.text, target.replacementLetters, replacement, target.fitLetters,
    target.lengthChange, target.initialCapital)
}

/**
 * Which exact word a bounded target means, for people: the word, its 1-based position among the run's
 * space-separated words, and which of the run's whole-word copies of it this is. Null for invalid bounds.
 */
export function boundedWordOccurrence(text: string, wordStart: number, wordEnd: number): {
  word: string; wordNumber: number; occurrence: number; occurrences: number
} | null {
  if (!wordBoundsMatch(text, wordStart, wordEnd)) return null
  const word = text.slice(wordStart, wordEnd)
  let wordNumber = 0
  let occurrence = 0
  let occurrences = 0
  let index = 0
  while (index < text.length) {
    if (text[index] === ' ') { index++; continue }
    let end = index
    while (end < text.length && text[end] !== ' ') end++
    if (index <= wordStart) wordNumber++
    if (text.slice(index, end) === word) {
      occurrences++
      if (index <= wordStart) occurrence++
    }
    index = end
  }
  return { word, wordNumber, occurrence, occurrences }
}

export function lengthChangeMatches(value: unknown): boolean {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const { letters, minLength, maxLength } = value as Record<string, unknown>
  return Array.isArray(letters) && letters.length >= 1 && letters.length <= 26 &&
    letters.every(letter => typeof letter === 'string' && /^[a-z]$/.test(letter)) &&
    new Set(letters).size === letters.length &&
    Number.isInteger(minLength) && Number.isInteger(maxLength) &&
    (minLength as number) >= 1 && (maxLength as number) >= (minLength as number) && (maxLength as number) <= 32
}

function letterMapMatches(letters: unknown): boolean {
  if (typeof letters !== 'object' || letters === null || Array.isArray(letters)) return false
  const entries = Object.entries(letters as Record<string, unknown>)
  return entries.length <= 26 && entries.every(([letter, options]) =>
    /^[a-z]$/.test(letter) && Array.isArray(options) && options.length <= 25 &&
    options.every(option => typeof option === 'string' && /^[a-z]$/.test(option) && option !== letter))
}

/**
 * Bounded word details are checked against the run text they describe. A target needs its text and its
 * same-advance offers; a preview or saved result needs `before`, and its `after` must differ from it only
 * inside the word, letter for letter, in lowercase (and only to offered letters when offers are present).
 * An unchanged `after` fails, with or without offers. Bounds with no text to check, half a pair or any
 * width, length or capital field fail closed.
 */
function boundedWordDetailsMatch(
  details: OriginalFontDigitDetails & OriginalFontWordDetails & OriginalFontWordContext
): boolean {
  const { wordStart, wordEnd } = details
  if (wordStart === undefined || wordEnd === undefined) return false
  if (details.fitQualified !== undefined || details.fitLetters !== undefined || details.lengthChange !== undefined ||
      details.lengthChanged !== undefined || details.initialCapital !== undefined) return false
  const hasText = details.text !== undefined
  const hasBefore = details.before !== undefined
  if (hasText === hasBefore) return false
  if (hasText) return details.replacementLetters !== undefined && wordBoundsMatch(details.text, wordStart, wordEnd)
  const before = details.before as string
  if (!wordBoundsMatch(before, wordStart, wordEnd) || typeof details.after !== 'string') return false
  const after = details.after
  if (after === before) return false
  if (details.replacementLetters !== undefined)
    return isBoundedWordReplacement(before, details.replacementLetters, after, wordStart, wordEnd)
  if (after.length !== before.length || !PRINTABLE_ASCII.test(after)) return false
  return before.slice(0, wordStart) === after.slice(0, wordStart) && before.slice(wordEnd) === after.slice(wordEnd) &&
    /^[a-z]+$/.test(after.slice(wordStart, wordEnd))
}

function originalWordDetailsMatch(
  details: OriginalFontDigitDetails & OriginalFontWordDetails & OriginalFontWordContext, strategy?: EditFontStrategy
): boolean {
  const letters = details.replacementLetters
  const fit = details.fitLetters
  if (details.wordStart !== undefined || details.wordEnd !== undefined)
    return strategy === undefined && details.originalFontWord === true &&
      details.originalFontDigit === undefined && details.replacementDigits === undefined &&
      typeof details.originalFont === 'string' && /^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(details.originalFont) &&
      (letters === undefined || letterMapMatches(letters)) && boundedWordDetailsMatch(details)
  return strategy === undefined && details.originalFontWord === true &&
    details.originalFontDigit === undefined && details.replacementDigits === undefined &&
    typeof details.originalFont === 'string' && /^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(details.originalFont) &&
    (letters === undefined || letterMapMatches(letters)) &&
    (details.fitQualified === undefined || details.fitQualified === true) &&
    (fit === undefined || (details.fitQualified === true && letterMapMatches(fit))) &&
    (details.initialCapital === undefined ||
      (details.fitQualified === true && details.lengthChanged === undefined &&
        typeof details.initialCapital === 'string' && /^[A-Z]$/.test(details.initialCapital))) &&
    (details.lengthChange === undefined ||
      (details.fitQualified === true && lengthChangeMatches(details.lengthChange))) &&
    (details.lengthChanged === undefined ||
      (details.lengthChanged === true && details.fitQualified === true && details.lengthChange === undefined))
}

/**
 * True only when `replacement` is `text` with just letters of its final lowercase word changed to offered
 * letters: `letters` (same advance) or, on a fit-qualified line, `fitLetters` (different advance). With
 * `lengthChange`, the word may instead be respelled with a different number of offered letters (at least
 * `minLength` and at most `maxLength`), with the text before the word unchanged. Leading letters it
 * shares with the old word need no offer, and none has to be shared.
 *
 * With `initialCapital`, the same-length word may instead be exactly the old word with only its first
 * letter capitalized to that offered capital: nothing else changes, in either case or letter.
 */
export function isFinalWordReplacement(
  text: string, letters: Readonly<Record<string, readonly string[]>> | undefined, replacement: string,
  fitLetters?: Readonly<Record<string, readonly string[]>>, lengthChange?: LengthChange,
  initialCapital?: string
): boolean {
  const before = Array.from(text)
  const after = Array.from(replacement)
  if (!before.length) return false
  let start = before.length
  while (start > 0 && /^[a-z]$/.test(before[start - 1])) start--
  if (start === before.length || (start > 0 && before[start - 1] !== ' ')) return false
  if (before.length !== after.length) {
    if (lengthChange === undefined || !lengthChangeMatches(lengthChange)) return false
    if (before.slice(0, start).some((character, index) => character !== after[index])) return false
    const word = before.slice(start)
    const next = after.slice(start)
    if (next.length < lengthChange.minLength || next.length > lengthChange.maxLength ||
        !next.every(letter => /^[a-z]$/.test(letter))) return false
    // Leading letters both spellings share stay as they are; every other new letter must be an offered
    // one. No leading letter has to survive: the whole word may be replaced.
    let keep = 0
    while (keep < word.length && keep < next.length && word[keep] === next[keep]) keep++
    return next.slice(keep).every(letter => lengthChange.letters.includes(letter))
  }
  if (initialCapital !== undefined && /^[A-Z]$/.test(initialCapital) && after[start] === initialCapital &&
      before[start].toUpperCase() === initialCapital)
    return before.every((character, index) => index === start || character === after[index])
  let changed = false
  for (let index = 0; index < before.length; index++) {
    if (before[index] === after[index]) continue
    if (index < start ||!((letters?.[before[index]] ?? []).includes(after[index]) ||
        (fitLetters?.[before[index]] ?? []).includes(after[index]))) return false
    changed = true
  }
  return changed
}

/** True only when `replacement` is `text` with its last character changed to one of the offered digits. */
export function isFinalDigitReplacement(text: string, digits: readonly string[] | undefined, replacement: string): boolean {
  const before = Array.from(text)
  const after = Array.from(replacement)
  if (!before.length || before.length !== after.length) return false
  const last = after[after.length - 1]
  return last !== before[before.length - 1] && (digits ?? []).includes(last) &&
    before.slice(0, -1).every((character, index) => character === after[index])
}

/** A native PDF text run, positioned in the displayed page coordinate system. */
export interface EditCopyTarget extends EditFontDetails, OriginalFontDigitDetails, OriginalFontWordDetails {
  id: string
  text: string
  rect: [number, number, number, number]
  row?: string
}

export interface EditCopyTargets {
  sha256: string
  pageIndex: number
  pageCount: number
  targets: EditCopyTarget[]
  targetCount: number
  capped: boolean
  nextOffset?: number | null
  pageImage?: string
  parentSha256?: string
}

/**
 * A binder page's claim about its original PDF. Main treats every field as a
 * claim to verify against its own input grants and the file's current bytes.
 */
export interface EditCopyOriginalRequest {
  path: string
  sha256: string
  pageCount: number
  /** 0-based physical page in the original PDF. */
  sourceIndex: number
}

/**
 * What a reopened binder page still records about its original PDF: the exact
 * bytes (SHA-256) and the 0-based physical page. It carries no path. Only the
 * person's native file choice can nominate a PDF to check against it.
 */
export interface EditCopyRecordedOrigin {
  sha256: string
  /** 0-based physical page in the original PDF. */
  sourceIndex: number
}

export interface EditCopyOriginalSelection {
  sourceId: string
  name: string
  folder: string
  sha256: string
  pageIndex: number
  pageCount: number
}

export type EditCopyEdit = {
  expectedSha256: string
  pageIndex: number
  targetId: string
  fontStrategy?: EditFontStrategy
} & ({ operation?: 'replace'; replacement: string } | { operation: 'remove'; replacement?: never })

export interface EditCopyPreview extends EditFontDetails, OriginalFontDigitDetails, OriginalFontWordDetails {
  sha256: string
  pageIndex: number
  targetId: string
  before: string
  after: string
  rect: EditCopyTarget['rect']
  previewId: string
  affectedLinks: number
  beforeImage?: string
  afterImage?: string
}

export interface EditCopySaved {
  output: string
  outputSha256: string
  /**
   * Opaque, main-owned handle for the text or image edit just saved by this window. It is
   * only an argument to `editCopyContinue`; it carries no path and is absent when main could
   * not verify the saved file or for a restore.
   */
  continueId?: string
}

/** A fresh source selection made by main from the exact saved copy. */
export interface EditCopyContinued {
  sourceId: string
  name: string
  sha256: string
}

/** One physical image use on a PDF page, not an image object shared by pages. */
export interface ImageCopyTarget {
  id: string
  rect: [number, number, number, number]
  width: number
  height: number
}

export interface ImageCopyTargets {
  sha256: string
  pageIndex: number
  pageCount: number
  targets: ImageCopyTarget[]
  targetCount: number
  capped: boolean
  nextOffset?: number | null
  pageImage?: string
  parentSha256?: string
}

export interface ImageCopyReplacement {
  replacementId: string
  name: string
  sha256: string
}

export interface ImageCopyEdit {
  expectedSha256: string
  pageIndex: number
  targetId: string
  replacementId: string
  expectedReplacementSha256: string
}

export interface ImageCopyPreview {
  sha256: string
  pageIndex: number
  targetId: string
  rect: ImageCopyTarget['rect']
  before: string
  after: string
  previewId: string
  affectedLinks: number
  replacementSha256: string
  beforeImage?: string
  afterImage?: string
}
