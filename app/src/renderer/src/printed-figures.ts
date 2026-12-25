import { sourceRectToPage, whollyVisible } from '../../shared/page-crop'
import { printedFigureCents, type BinderPage, type Tape, type TapeSource } from './session'

export { printedFigureCents } from './session'

export const FIND_TAPE_LINE_LIMIT = 1000
export function canAppendFoundFigure(tape: Pick<Tape, 'entries' | 'footing'>): boolean {
  return !tape.footing && tape.entries.length < FIND_TAPE_LINE_LIMIT
}

type Box = [number, number, number, number]
/**
 * `amount` is present only on a figure the engine assembled from a bare amount
 * and its separate, ink-verified sign tokens. `t`/`box` then span just those
 * tokens, and `amount` names the amount alone, which is what a plain search
 * hit highlights.
 */
type Word = { t: string; box: Box; row?: string; rawOccurrenceCount?: number; amount?: { t: string; box: Box } }
export type TapeSourceCandidate = {
  source: TapeSource; value: number; negative: boolean; context: string
  /** The bare amount inside a separated-sign figure, in the same page frame as `source.rect`. */
  anchor?: { text: string; rect: Box }
}

function validBox(value: unknown): value is Box {
  return Array.isArray(value) && value.length === 4 &&
    value.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) &&
    value[0] < value[2] && value[1] < value[3]
}

function validWord(value: unknown): value is Word {
  if (!value || typeof value !== 'object') return false
  const word = value as Partial<Word>
  if (typeof word.t !== 'string' || !validBox(word.box)) return false
  if (word.amount === undefined) return true
  const amount = word.amount as Partial<NonNullable<Word['amount']>> | null
  // The bare amount must sit inside the span the figure claims.
  return !!amount && typeof amount.t === 'string' && validBox(amount.box) &&
    amount.box[0] >= word.box[0] - 0.00001 && amount.box[1] >= word.box[1] - 0.00001 &&
    amount.box[2] <= word.box[2] + 0.00001 && amount.box[3] <= word.box[3] + 0.00001
}

/**
 * Engine words are in the PDF's intrinsic display frame. Apply the user's turn
 * and crop. Null when any of the word is in the hidden part of a cropped page:
 * a figure nobody can see whole is not offered or confirmed.
 */
function pageRect(box: Word['box'], page: BinderPage): Word['box'] | null {
  const rect = sourceRectToPage(box, page)
  if (!page.crop) return rect
  return whollyVisible(rect) ? rect.map((edge) => Math.min(1, Math.max(0, edge))) as Word['box'] : null
}

export function isPrintedAmount(text: string): boolean {
  return printedFigureCents(text) !== null
}

export function printedFigures(words: unknown[], page: BinderPage, fingerprint: string, sourceIndex: number): TapeSourceCandidate[] {
  return words.filter(validWord).flatMap((word) => {
    if (word.rawOccurrenceCount !== 1) return []
    // A whole extracted word gives us an exact character box. Mixed text runs
    // cannot be narrowed honestly with this API, so they are not link targets.
    const cents = printedFigureCents(word.t)
    if (cents === null) return []
    // A separated sign only ever makes a figure negative. If the assembled text
    // somehow reads positive, the sign was not understood: never fall back to
    // the bare amount.
    if (word.amount && !(cents < 0 || Object.is(cents, -0))) return []
    const rect = pageRect(word.box, page)
    const anchor = word.amount && pageRect(word.amount.box, page)
    if (!rect || (word.amount && !anchor)) return []
    const nearby = (typeof word.row === 'string' && word.row.trim() ? word.row : word.t).slice(0, 150)
    return [{
      source: { page: page.id, rect, text: word.t,
        fingerprint, sourceIndex },
      value: Math.abs(cents) / 100,
      negative: cents < 0 || Object.is(cents, -0),
      context: nearby || word.t,
      ...(word.amount && anchor ? { anchor: { text: word.amount.t, rect: anchor } } : {})
    }]
  })
}

function sameEdges(first: readonly number[], second: readonly number[], tolerance: number): boolean {
  return first.length === second.length && first.every((edge, i) => Math.abs(edge - second[i]) < tolerance)
}

/** Only an independently extracted whole PDF word can substantiate a Find hit. */
export function verifiedFindFigure(words: unknown[], page: BinderPage, fingerprint: string, sourceIndex: number,
  hit: { text: string; rect: Word['box']; source: string }): TapeSourceCandidate | null {
  if (hit.source !== 'native') return null
  // A hit names a raw word. When that word is the amount of a figure with
  // separate sign tokens, the figure (sign and amount, nothing else) is what
  // gets linked; the bare amount is never linked on its own.
  const matches = printedFigures(words, page, fingerprint, sourceIndex).filter(({ source, anchor }) =>
    (source.text === hit.text && sameEdges(source.rect, hit.rect, 0.00001)) ||
    (!!anchor && anchor.text === hit.text && sameEdges(anchor.rect, hit.rect, 0.00001)))
  return matches.length === 1 ? matches[0] : null
}

function matchedSourceWord(words: unknown[], page: BinderPage, source: TapeSource): Word | undefined {
  return words.filter(validWord).find((word) => {
    if (word.t !== source.text) return false
    const rect = pageRect(word.box, page)
    return !!rect && rect.every((n, i) => Math.abs(n - source.rect[i]) < 0.003)
  })
}

export function sourceWordPresent(words: unknown[], page: BinderPage, source: TapeSource): boolean {
  return !!matchedSourceWord(words, page, source)
}

/** A display-only row label from the verified extraction; never stored on the tape. */
export function sourceWordContext(words: unknown[], page: BinderPage, source: TapeSource): string | undefined {
  return matchedSourceWord(words, page, source)?.row?.trim() || undefined
}
