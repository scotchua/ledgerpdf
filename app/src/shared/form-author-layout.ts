import type { FormAuthorRect } from './form-author'

/** The parts of a planned field that decide where it sits. */
export interface PlacedField {
  name: string
  kind: string
  page_index: number
  rect: FormAuthorRect
  options?: { rect?: FormAuthorRect; page_number?: number }[]
  widgets?: { rect: FormAuthorRect; page_number: number }[]
}

export interface PlacedBox { page_index: number; rect: FormAuthorRect }

const round6 = (n: number): number => Math.round(n * 1e6) / 1e6

/** The boxes a field really puts on the pages: one per radio option or linked copy. */
export function fieldBoxes(field: PlacedField): PlacedBox[] {
  if (field.kind === 'radio' && field.options?.length)
    return field.options.map(option => ({
      page_index: option.page_number === undefined ? field.page_index : option.page_number - 1,
      rect: option.rect ?? field.rect
    }))
  if (field.widgets?.length)
    return field.widgets.map(widget => ({ page_index: widget.page_number - 1, rect: widget.rect }))
  return [{ page_index: field.page_index, rect: field.rect }]
}

/** The engine's own overlap rule, so the builder and the save agree. Touching edges are fine. */
export function boxesOverlap(a: FormAuthorRect, b: FormAuthorRect): boolean {
  const eps = 1e-6
  return a[0] < b[0] + b[2] - eps && b[0] < a[0] + a[2] - eps &&
    a[1] < b[1] + b[3] - eps && b[1] < a[1] + a[3] - eps
}

/** One plain sentence for each pair of fields that overlap, naming both. */
export function overlapProblems(fields: readonly PlacedField[], limit = 10): string[] {
  const found: string[] = []
  const boxes = fields.map(fieldBoxes)
  for (let i = 0; i < fields.length; i++) {
    for (let j = i; j < fields.length && found.length < limit; j++) {
      const hit = boxes[i].find((a, at) => boxes[j].some((b, other) =>
        (i !== j || other > at) && a.page_index === b.page_index && boxesOverlap(a.rect, b.rect)))
      if (!hit) continue
      found.push(i === j
        ? `Two boxes of "${fields[i].name}" overlap on page ${hit.page_index + 1}. Move one of them.`
        : `"${fields[i].name}" and "${fields[j].name}" overlap on page ${hit.page_index + 1}. Move or resize one of them.`)
    }
  }
  return found
}

/**
 * How far to move a group of boxes, from where it stands, so none covers a taken box or leaves the page.
 * Looks down the page first, then across. Stays put when the page has no room; the overlap is then named.
 */
export function freeSpot(group: readonly FormAuthorRect[], taken: readonly FormAuthorRect[],
  gap: [number, number]): [number, number] {
  const left = Math.min(...group.map(r => r[0])), top = Math.min(...group.map(r => r[1]))
  const right = Math.max(...group.map(r => r[0] + r[2])), bottom = Math.max(...group.map(r => r[1] + r[3]))
  const fits = (dx: number, dy: number): boolean => group.every(r => {
    const moved: FormAuthorRect = [round6(r[0] + dx), round6(r[1] + dy), r[2], r[3]]
    return moved[0] >= 0 && moved[1] >= 0 && moved[0] + moved[2] <= 1 + 1e-9 && moved[1] + moved[3] <= 1 + 1e-9 &&
      !taken.some(other => boxesOverlap(moved, other))
  })
  const steps = (from: number, size: number, step: number): number[] => {
    const forward: number[] = [], wrapped: number[] = []
    for (let at = from; at + size <= 1 + 1e-9; at += step) forward.push(at - from)
    for (let at = step; at < from; at += step) wrapped.push(at - from)
    return [...forward, ...wrapped]
  }
  const downs = steps(top, bottom - top, bottom - top + gap[1])
  for (const dx of steps(left, right - left, right - left + gap[0]))
    for (const dy of downs)
      if (fits(dx, dy)) return [dx, dy]
  return [0, 0]
}

export function moveBox(rect: FormAuthorRect, by: [number, number]): FormAuthorRect {
  return [round6(rect[0] + by[0]), round6(rect[1] + by[1]), rect[2], rect[3]]
}

/** Field names out of a comma-separated list, ignoring spaces and an unfinished last entry. */
export function parseFieldList(text: string): string[] {
  return text.split(',').map(name => name.trim()).filter(Boolean)
}
