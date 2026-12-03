import { parseMoney, type BinderPage, type Tape, type TapeSource } from './session'

export const FIND_TAPE_LINE_LIMIT = 1000
export function canAppendFoundFigure(tape: Pick<Tape, 'entries' | 'footing'>): boolean {
  return !tape.footing && tape.entries.length < FIND_TAPE_LINE_LIMIT
}

type Word = { t: string; box: [number, number, number, number]; row?: string; rawOccurrenceCount?: number }
export type TapeSourceCandidate = { source: TapeSource; value: number; negative: boolean; context: string }

function validWord(value: unknown): value is Word {
  if (!value || typeof value !== 'object') return false
  const word = value as Partial<Word>
  return typeof word.t === 'string' && Array.isArray(word.box) && word.box.length === 4 &&
    word.box.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) &&
    word.box[0] < word.box[2] && word.box[1] < word.box[3]
}

/** Engine words are in the PDF's intrinsic display frame. Apply the user's turn. */
function rotatedRect(box: Word['box'], degrees: number): Word['box'] {
  const turn = ((degrees % 360) + 360) % 360
  const corners: Array<[number, number]> = [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]]
  const points = corners.map(([x, y]): [number, number] =>
    turn === 90 ? [1 - y, x] : turn === 180 ? [1 - x, 1 - y] : turn === 270 ? [y, 1 - x] : [x, y])
  return [Math.min(...points.map((p) => p[0])), Math.min(...points.map((p) => p[1])),
    Math.max(...points.map((p) => p[0])), Math.max(...points.map((p) => p[1]))]
}

export function printedFigureCents(text: string): number | null {
  let magnitude = text
  let negative = false
  if (magnitude.startsWith('(') && magnitude.endsWith(')')) {
    magnitude = magnitude.slice(1, -1)
    negative = true
  } else if (/^[-−]/.test(magnitude)) {
    magnitude = magnitude.slice(1)
    negative = true
  } else if (magnitude.endsWith('-')) {
    magnitude = magnitude.slice(0, -1)
    negative = true
  } else if (/^[£€$][-−]/.test(magnitude)) {
    magnitude = magnitude.slice(0, 1) + magnitude.slice(2)
    negative = true
  }
  if (!/^[£€$]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?$/.test(magnitude)) return null
  const read = parseMoney(magnitude)
  if (!read || !Number.isSafeInteger(read.cents) || Math.round(Math.abs(read.cents) / 100 * 100) !== Math.abs(read.cents))
    return null
  return negative ? -read.cents : read.cents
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
    const nearby = (typeof word.row === 'string' && word.row.trim() ? word.row : word.t).slice(0, 150)
    return [{
      source: { page: page.id, rect: rotatedRect(word.box, page.rotate), text: word.t,
        fingerprint, sourceIndex },
      value: Math.abs(cents) / 100,
      negative: cents < 0 || Object.is(cents, -0),
      context: nearby || word.t
    }]
  })
}

/** Only an independently extracted whole PDF word can substantiate a Find hit. */
export function verifiedFindFigure(words: unknown[], page: BinderPage, fingerprint: string, sourceIndex: number,
  hit: { text: string; rect: Word['box']; source: string }): TapeSourceCandidate | null {
  if (hit.source !== 'native') return null
  const matches = printedFigures(words, page, fingerprint, sourceIndex).filter(({ source }) =>
    source.text === hit.text && source.rect.every((edge, i) => Math.abs(edge - hit.rect[i]) < 0.00001))
  return matches.length === 1 ? matches[0] : null
}

function matchedSourceWord(words: unknown[], page: BinderPage, source: TapeSource): Word | undefined {
  return words.filter(validWord).find((word) => {
    if (word.t !== source.text) return false
    const rect = rotatedRect(word.box, page.rotate)
    return rect.every((n, i) => Math.abs(n - source.rect[i]) < 0.003)
  })
}

export function sourceWordPresent(words: unknown[], page: BinderPage, source: TapeSource): boolean {
  return !!matchedSourceWord(words, page, source)
}

/** A display-only row label from the verified extraction; never stored on the tape. */
export function sourceWordContext(words: unknown[], page: BinderPage, source: TapeSource): string | undefined {
  return matchedSourceWord(words, page, source)?.row?.trim() || undefined
}
