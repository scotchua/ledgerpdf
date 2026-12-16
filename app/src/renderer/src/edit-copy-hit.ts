/** Pure hit testing for Edit a copy page clicks. No DOM, no React. */
import { wordBoundsMatch } from '../../shared/edit-copy'

type Rect = [number, number, number, number]

/** A finite, non-empty rectangle in page fractions. */
function validRect(value: unknown): value is Rect {
  return Array.isArray(value) && value.length === 4 &&
    value.every((n) => typeof n === 'number' && Number.isFinite(n)) &&
    value[0] < value[2] && value[1] < value[3]
}

/** Both images and text runs use this hit tester. */
function fields(target: unknown): Record<string, unknown> {
  return typeof target === 'object' && target !== null ? target as Record<string, unknown> : {}
}

/** An internal lowercase word, 1 to 32 letters, with a space on both sides, inside printable ASCII run text. */
function boundedWord(target: Record<string, unknown>): boolean {
  const { text, wordStart, wordEnd } = target
  return wordBoundsMatch(text, wordStart, wordEnd)
}

function unbounded(target: Record<string, unknown>): boolean {
  return target.wordStart === undefined && target.wordEnd === undefined
}

/**
 * When a click lands exactly on an original-font word and also on the run that encloses it, return the word.
 * Every condition must hold; anything else stays ambiguous.
 */
export function boundedWordHit<T extends { id: string; rect: Rect }>(hits: T[]): T | undefined {
  if (hits.length !== 2) return undefined
  const [a, b] = hits.map(fields)
  if (a.originalFontWord !== true || b.originalFontWord !== true) return undefined
  if (typeof a.id !== 'string' || typeof b.id !== 'string' || a.id === b.id) return undefined
  if (typeof a.text !== 'string' || a.text !== b.text) return undefined
  const aWord = boundedWord(a), bWord = boundedWord(b)
  let innerIndex: number
  if (aWord && !bWord && unbounded(b)) innerIndex = 0
  else if (bWord && !aWord && unbounded(a)) innerIndex = 1
  else return undefined
  const inner = innerIndex === 0 ? a : b
  const outer = innerIndex === 0 ? b : a
  const innerRect = inner.rect, outerRect = outer.rect, runRect = inner.runRect
  if (!validRect(innerRect) || !validRect(outerRect) || !validRect(runRect)) return undefined
  if (!runRect.every((n, index) => n === outerRect[index])) return undefined
  const [il, it, ir, ib] = innerRect, [ol, ot, or, ob] = outerRect
  if (il < ol || it < ot || ir > or || ib > ob) return undefined
  if (il === ol && it === ot && ir === or && ib === ob) return undefined
  return hits[innerIndex]
}

/** Resolve a touch against the actual target rectangle, then a 44px minimum area. */
export function targetAtPoint<T extends { id: string; rect: Rect }>(
  targets: T[], x: number, y: number, width: number, height: number): { target?: T; nearby?: T[] } {
  const measured = targets.map((target) => {
    const [left, top, right, bottom] = target.rect
    const x1 = left * width, y1 = top * height, x2 = right * width, y2 = bottom * height
    const cx = (x1 + x2) / 2, cy = (y1 + y2) / 2
    const distance = Math.hypot(Math.max(x1 - x, 0, x - x2), Math.max(y1 - y, 0, y - y2))
    const exact = x >= x1 && x <= x2 && y >= y1 && y <= y2
    const expanded = Math.abs(x - cx) <= Math.max(22, (x2 - x1) / 2) &&
      Math.abs(y - cy) <= Math.max(22, (y2 - y1) / 2)
    return { target, distance, exact, expanded }
  })
  const exact = measured.filter((item) => item.exact)
  if (exact.length === 1) return { target: exact[0].target }
  if (exact.length > 1) {
    const word = boundedWordHit(exact.map((item) => item.target))
    if (word) return { target: word }
    return { nearby: exact.map((item) => item.target) }
  }
  const nearby = measured.filter((item) => item.expanded).sort((a, b) => a.distance - b.distance)
  if (!nearby.length) return {}
  if (nearby.length === 1 || nearby[1].distance - nearby[0].distance > 3)
    return { target: nearby[0].target }
  return { nearby: nearby.filter((item) => item.distance - nearby[0].distance <= 3).map((item) => item.target) }
}
