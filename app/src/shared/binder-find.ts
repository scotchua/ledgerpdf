import { turnedToPage, type PageCrop } from './page-crop'

/** A bounded, source-local search request from the desktop renderer. */
export type BinderFindBatchRequest = {
  path: string
  sha256: string
  pages: Array<{ pageId: string; index: number; rotate: number; crop?: PageCrop }>
  query: string
  ocr: boolean
  limit: number
  /** Retry a capped window, skipping this many matches in its original order. */
  offset?: number
}

export type BinderFindHit = {
  pageId: string
  text: string
  row: string
  rect: [number, number, number, number]
  source: 'native' | 'ocr' | 'unverified'
  confidence?: number
}

export type BinderFindBatchResult = {
  hits: BinderFindHit[]
  skipped: number
  truncated: number
  capped: boolean
  ocrErrors?: Array<{ pageId: string; error: string }>
  /** Text matched, but its box had no visible intersection with the page. */
  unlocatable?: number
}

export type BinderFindWirePage = {
  index: number
  /** The source page's own /Rotate, read by the engine from the verified bytes. */
  source_rotate?: number
  text: string
  has_text: boolean
  words_truncated?: boolean
  source?: string
  words?: BinderFindWord[]
  ocr_error?: string
  ocr_engine?: string
}

/** Native text is read together; scans and exhausted word budgets retry alone. */
export async function readTextWindow(
  indices: number[], useOcr: boolean,
  read: (wanted: number[], withOcr: boolean) => Promise<BinderFindWirePage[]>
): Promise<Map<number, BinderFindWirePage>> {
  const checked = (wirePages: BinderFindWirePage[], wanted: number[]): Map<number, BinderFindWirePage> => {
    if (!Array.isArray(wirePages) || wirePages.length > wanted.length) throw new Error('Invalid source text response.')
    const found = new Map<number, BinderFindWirePage>()
    for (const wire of wirePages) {
      // Older singleton responders omitted index; a batch has no safe fallback.
      const rawIndex: unknown = (wire as { index?: unknown } | null)?.index
      const index = rawIndex === undefined && wanted.length === 1 && wirePages.length === 1
        ? wanted[0] : rawIndex
      if (typeof index !== 'number' || !Number.isSafeInteger(index) ||
          !wanted.includes(index) || found.has(index)) {
        throw new Error('Invalid source page index in text response.')
      }
      found.set(index, wire)
    }
    if (wanted.some((index) => !found.has(index))) {
      throw new Error('A requested source page is unavailable. Check whether the document changed after import.')
    }
    return found
  }
  const byIndex = checked(await read(indices, useOcr && indices.length === 1), indices)
  if (indices.length > 1) {
    for (const index of indices) {
      const batched = byIndex.get(index)
      if (!batched?.words_truncated && !(useOcr && !batched?.has_text)) continue
      const single = checked(await read([index], useOcr), [index])
      byIndex.set(index, single.get(index)!)
    }
  }
  return byIndex
}

export interface BinderFindWord {
  t: string
  row?: string
  /** Private validated extraction only: raw words with identical text and box. */
  rawOccurrenceCount?: number
  /** Private validated extraction only: the bare amount inside a signed figure `t` spans. */
  amount?: { t: string; box: [number, number, number, number] }
  nx: number
  ny: number
  box: [number, number, number, number]
  r?: number
  ro?: number
  conf?: number
}

/** Locate a phrase within one printed row, preserving a single-word hit's old shape. */
export function phraseWords(words: BinderFindWord[], text: string, needle: string, vertical: boolean): BinderFindWord[] {
  const lines = text.split(/\r?\n/).map((line) => line.replace(/\s+/g, ' ').trim().toLowerCase())
  const firstToken = needle.split(' ')[0]
  const maxWords = Math.min(64, needle.split(' ').length + 5)
  const hits: BinderFindWord[] = []
  const hasNativeRows = words.every((word) => Number.isInteger(word.r) && Number.isInteger(word.ro))
  const rows = new Map<number, BinderFindWord[]>()
  if (hasNativeRows) {
    for (const word of words) {
      const row = word.r!
      if (!rows.has(row)) rows.set(row, [])
      rows.get(row)!.push(word)
    }
  }
  const candidates = hasNativeRows
    ? [...rows.entries()].sort(([a], [b]) => a - b).map(([, row]) => row.sort((a, b) => a.ro! - b.ro!))
    : [words]
  for (const row of candidates) for (let i = 0; i < row.length; i++) {
    if (!row[i].t.toLowerCase().includes(firstToken)) continue
    let phrase = ''
    for (let j = i; j < row.length && j < i + maxWords; j++) {
      phrase += (j === i ? '' : ' ') + row[j].t
      if (phrase.length > 256) break
      const matchAt = phrase.toLowerCase().indexOf(needle)
      if (matchAt < 0) continue
      if (matchAt >= row[i].t.length) continue
      const matched = row.slice(i, j + 1)
      if (!hasNativeRows) {
        if (!lines.some((line) => line.includes(phrase.toLowerCase()))) break
        const sameRow = matched.every((word) => {
          const first = matched[0].box
          const current = word.box
          const firstCross = vertical ? (first[0] + first[2]) / 2 : (first[1] + first[3]) / 2
          const currentCross = vertical ? (current[0] + current[2]) / 2 : (current[1] + current[3]) / 2
          const firstHeight = vertical ? first[2] - first[0] : first[3] - first[1]
          const currentHeight = vertical ? current[2] - current[0] : current[3] - current[1]
          return Math.abs(currentCross - firstCross) <= 0.6 * Math.max(firstHeight, currentHeight)
        })
        if (!sameRow) break
      }
      const box: BinderFindWord['box'] = [
        Math.min(...matched.map((word) => word.box[0])),
        Math.min(...matched.map((word) => word.box[1])),
        Math.max(...matched.map((word) => word.box[2])),
        Math.max(...matched.map((word) => word.box[3]))
      ]
      const confidence = matched.map((word) => word.conf).filter((value): value is number => value !== undefined)
      hits.push({
        t: phrase,
        nx: Number(((box[0] + box[2]) / 2).toFixed(5)),
        ny: Number(((box[1] + box[3]) / 2).toFixed(5)),
        box,
        ...(confidence.length ? { conf: Math.min(...confidence) } : {})
      })
      break
    }
  }
  return hits
}

export function matchingWords(words: BinderFindWord[], text: string, needle: string, vertical: boolean): BinderFindWord[] {
  return needle.includes(' ')
    ? phraseWords(words, text, needle, vertical)
    : words.filter((word) => word.t.toLowerCase().includes(needle))
}

/** A whole quarter turn normalised to 0, 90, 180 or 270; null for anything else. */
export function quarterTurn(degrees: unknown): 0 | 90 | 180 | 270 | null {
  if (typeof degrees !== 'number' || !Number.isInteger(degrees)) return null
  const turn = ((degrees % 360) + 360) % 360
  return turn % 90 === 0 ? (turn as 0 | 90 | 180 | 270) : null
}

/**
 * The total clockwise turn between a source page's printed (upright user-space)
 * frame and the binder's display: the source /Rotate plus the binder's own delta.
 * Turns that cancel (source 90 with binder 270) give 0. Null if either is not a
 * quarter turn.
 */
export function printedFrameTurn(sourceRotate: unknown, binderRotate: unknown): 0 | 90 | 180 | 270 | null {
  const source = quarterTurn(sourceRotate)
  const binder = quarterTurn(binderRotate)
  return source === null || binder === null ? null : quarterTurn(source + binder)
}

function turnPoint(x: number, y: number, deg: number): [number, number] {
  if (deg === 90) return [1 - y, x]
  if (deg === 180) return [1 - x, 1 - y]
  if (deg === 270) return [y, 1 - x]
  return [x, y]
}

/**
 * A display-space box in the printed frame, given the total turn from
 * `printedFrameTurn`. Printed rows run along the printed x axis whatever the
 * display orientation, so row and column decisions must use this frame.
 */
export function printedBox(box: BinderFindWord['box'], totalTurn: number): BinderFindWord['box'] {
  const back = (360 - totalTurn) % 360
  const [x0, y0, x1, y1] = box
  const corners = [turnPoint(x0, y0, back), turnPoint(x1, y0, back), turnPoint(x1, y1, back), turnPoint(x0, y1, back)]
  const xs = corners.map(([x]) => x)
  const ys = corners.map(([, y]) => y)
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
    .map((v) => Number(v.toFixed(5))) as BinderFindWord['box']
}

/** Centre of a word along the printed row (printed x), five decimals. This is the `px` binder_find prints. */
export function printedColumn(box: BinderFindWord['box'], totalTurn: number): number {
  const printed = printedBox(box, totalTurn)
  return Number(((printed[0] + printed[2]) / 2).toFixed(5))
}

/**
 * A turned box on the page as the binder shows it. Call it after phrases are matched, so a cropped
 * page still joins only words that really sit together. The hidden part lands outside 0 to 1.
 */
export function cropFindBox(box: BinderFindWord['box'], page: { rotate: number; crop?: PageCrop }): BinderFindWord['box'] {
  if (!page.crop) return box
  return [...turnedToPage(box[0], box[1], page), ...turnedToPage(box[2], box[3], page)]
    .map((v) => Number(v.toFixed(7))) as BinderFindWord['box']
}

/** Engine coordinates already include PDF /Rotate; this applies the binder's additional turn. */
export function rotateFindWord(word: BinderFindWord, deg: number): BinderFindWord {
  const turn = (x: number, y: number): [number, number] => {
    const r = ((deg % 360) + 360) % 360
    if (r === 90) return [1 - y, x]
    if (r === 180) return [1 - x, 1 - y]
    if (r === 270) return [y, 1 - x]
    return [x, y]
  }
  if (!deg) return word
  const [nx, ny] = turn(word.nx, word.ny)
  const [x0, y0, x1, y1] = word.box
  const corners = [turn(x0, y0), turn(x1, y0), turn(x1, y1), turn(x0, y1)]
  const xs = corners.map(([x]) => x)
  const ys = corners.map(([, y]) => y)
  return {
    ...word,
    nx: Number(nx.toFixed(5)), ny: Number(ny.toFixed(5)),
    box: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
      .map((v) => Number(v.toFixed(5))) as BinderFindWord['box']
  }
}
