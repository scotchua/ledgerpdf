import type { CropMargins } from '../../shared/page-crop'

/**
 * The draggable crop frame, as arithmetic.
 *
 * Everything is in points on the whole page as the person sees it, so the frame
 * and the four margin fields are the same numbers.
 */
export type FrameHandle = 'move' | 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw'
export interface PageSize { w: number; h: number }

/** A drag never makes the frame smaller than this. Typed margins may go further. */
export const MIN_FRAME_POINTS = 12

const tenth = (value: number): number => Math.round(value * 10) / 10
const between = (value: number, low: number, high: number): number => Math.min(Math.max(value, low), Math.max(low, high))

/** Where the margins are after moving or resizing the frame by `dx`, `dy` points. */
export function dragFrame(from: CropMargins, handle: FrameHandle, dx: number, dy: number, page: PageSize): CropMargins {
  if (handle === 'move') {
    const x = between(dx, -from.left, from.right)
    const y = between(dy, -from.top, from.bottom)
    return {
      left: tenth(from.left + x), right: tenth(from.right - x),
      top: tenth(from.top + y), bottom: tenth(from.bottom - y)
    }
  }
  const next = { ...from }
  if (handle.includes('w')) next.left = tenth(between(from.left + dx, 0, page.w - from.right - MIN_FRAME_POINTS))
  if (handle.includes('e')) next.right = tenth(between(from.right - dx, 0, page.w - from.left - MIN_FRAME_POINTS))
  if (handle.includes('n')) next.top = tenth(between(from.top + dy, 0, page.h - from.bottom - MIN_FRAME_POINTS))
  if (handle.includes('s')) next.bottom = tenth(between(from.bottom - dy, 0, page.h - from.top - MIN_FRAME_POINTS))
  return next
}

/** A frame drawn from one point to another, or null while it is too small to be meant. */
export function drawFrame(a: { x: number; y: number }, b: { x: number; y: number }, page: PageSize): CropMargins | null {
  const x0 = between(Math.min(a.x, b.x), 0, page.w)
  const x1 = between(Math.max(a.x, b.x), 0, page.w)
  const y0 = between(Math.min(a.y, b.y), 0, page.h)
  const y1 = between(Math.max(a.y, b.y), 0, page.h)
  if (x1 - x0 < MIN_FRAME_POINTS || y1 - y0 < MIN_FRAME_POINTS) return null
  return { left: tenth(x0), top: tenth(y0), right: tenth(page.w - x1), bottom: tenth(page.h - y1) }
}

export const EDGES = ['left', 'top', 'right', 'bottom'] as const
export type MarginDraft = Record<(typeof EDGES)[number], string>

export function draftFromMargins(margins: CropMargins): MarginDraft {
  return { left: String(margins.left), top: String(margins.top), right: String(margins.right), bottom: String(margins.bottom) }
}

/** The typed margins, or why they cannot be used on the page being shown. */
export function readDraft(draft: MarginDraft, page: PageSize): { margins: CropMargins } | { error: string } {
  if (EDGES.some((edge) => !/^\d{1,5}(?:\.\d{1,3})?$/.test(draft[edge].trim()))) {
    return { error: 'Enter each margin as a number of points, zero or more, with up to three decimals.' }
  }
  const margins: CropMargins = {
    left: Number(draft.left), top: Number(draft.top), right: Number(draft.right), bottom: Number(draft.bottom)
  }
  if (page.w - margins.left - margins.right < 1 || page.h - margins.top - margins.bottom < 1) {
    return { error: 'Those margins leave nothing to see. Leave at least one point in each direction.' }
  }
  return { margins }
}

export function isZero(margins: CropMargins): boolean {
  return EDGES.every((edge) => margins[edge] === 0)
}
