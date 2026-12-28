// The sidecar exits after each request. Only the open workspace owns these edits.
export interface OcrTarget {
  fileSha256: string
  pageIndex: number
  wordId: string
  originalText: string
  box: number[]
}

export interface OcrChange extends OcrTarget {
  correctedText: string
  correctionId: string
  restoreOriginal: boolean
}

export interface OcrHistory {
  entries: OcrChange[]
  position: number
}

export const emptyOcrHistory: OcrHistory = { entries: [], position: 0 }

export function currentWords(history: OcrHistory): Map<string, string> {
  const words = new Map<string, string>()
  for (const change of history.entries.slice(0, history.position)) {
    const key = wordKey(change.pageIndex, change.wordId)
    if (change.restoreOriginal) words.delete(key)
    else words.set(key, change.correctedText)
  }
  return words
}

export const wordKey = (page: number, id: string) => page + ':' + id

function sameBox(value: unknown, box: number[]): boolean {
  return Array.isArray(value) && value.length === 4 && box.length === 4 &&
    value.every((n, i) => Number.isFinite(n) && n === box[i])
}

type Row = Record<string, unknown>

/** The one matching object. None or several is not an identity. */
function only(list: unknown, match: (item: Row) => boolean): Row | null {
  if (!Array.isArray(list)) return null
  const found = list.filter(item => !!item && typeof item === 'object' && match(item))
  return found.length === 1 ? found[0] : null
}

/** Compares amounts only. Never shown or copied. Null for anything but one plain US amount. */
function amountKey(text: string): string | null {
  const m = /^([-−–(]?)([$€£¥]?)([-−–]?)(\d+|\d{1,3}(?:,\d{3})+)(\.\d{1,8})?([-−–)]|CR|DR)?$/i.exec(text)
  if (!m || text.length > 256 || (m[1] === '(') !== (m[6] === ')')) return null
  const marks = [m[1], m[3], m[6] === ')' ? '' : m[6]].filter(Boolean)
  if (marks.length > 1) return null
  const digits = m[4].replace(/,/g, '').replace(/^0+(?=\d)/, '') + (m[5] ?? '').replace(/\.?0+$/, '')
  return (marks.length && !/^DR$/i.test(marks[0]) && digits !== '0' ? '-' : '') + digits
}

/**
 * The one other amount string that OCR observed for this exact word, or null.
 * The engine numbers words p0_ocrw3 and their evidence p0_fin3. Only its
 * CONFLICTING state means the readings hold different exact values or signs.
 */
export function conflictingReading(ocr: unknown, target: OcrTarget): string | null {
  const run = ocr as Row | null | undefined
  const id = /^p(\d+)_ocrw(\d+)$/.exec(target.wordId)
  if (!id || id[1] !== String(target.pageIndex) ||
      !/^[a-f0-9]{64}$/.test(target.fileSha256) || run?.fileSha256 !== target.fileSha256) return null
  const page = only((run?.pages as Row | undefined)?.items, p => p.pageIndex === target.pageIndex)
  if (!page || page.pageNumber !== target.pageIndex + 1) return null
  const word = only(page.words, w => w.wordId === target.wordId)
  if (!word || word.text !== target.originalText || !sameBox(word.box, target.box)) return null
  const ref = word.sourceRef as Row | null | undefined
  if (ref && (ref.fileSha256 !== target.fileSha256 || ref.pageIndex !== target.pageIndex ||
      ref.pageNumber !== target.pageIndex + 1 || !sameBox(ref.box, target.box))) return null

  const record = only(page.financialConsensus, r => r.fieldId === `p${id[1]}_fin${id[2]}`)
  if (!record || record.pageIndex !== target.pageIndex || !sameBox(record.box, target.box) ||
      record.reviewStatus !== 'CONFLICTING' || record.nativeText != null) return null
  const seen = record.observations
  if (!Array.isArray(seen) || !seen.every(o => o && typeof o.backend === 'string' && o.backend &&
      typeof o.rawText === 'string' && !o.isNativeText)) return null
  const texts = [...new Set<string>(seen.map(o => o.rawText))]
  // A third reading, even a malformed one, leaves no single alternative to offer.
  if (texts.length !== 2 || !texts.includes(target.originalText)) return null
  const other = texts[0] === target.originalText ? texts[1] : texts[0]
  const before = amountKey(target.originalText), after = amountKey(other)
  return before !== null && after !== null && before !== after ? other : null
}

export function verifiedChange(target: OcrTarget, text: string, result: unknown, restoreOriginal = false): OcrChange | null {
  if (!result || typeof result !== 'object') return null
  const r = result as Record<string, unknown>
  const ref = r.sourceRef as Record<string, unknown> | undefined
  if (r.sessionOnly !== true || typeof r.correctionId !== 'string' || !r.correctionId ||
      r.wordId !== target.wordId || r.pageIndex !== target.pageIndex || r.fileSha256 !== target.fileSha256 ||
      r.originalText !== target.originalText || r.correctedText !== text ||
      ref?.fileSha256 !== target.fileSha256 || ref.pageIndex !== target.pageIndex ||
      ref.pageNumber !== target.pageIndex + 1 || ref.provenance !== 'ocr' || !sameBox(ref.box, target.box)) return null
  return { ...target, correctedText: text, correctionId: r.correctionId, restoreOriginal }
}
