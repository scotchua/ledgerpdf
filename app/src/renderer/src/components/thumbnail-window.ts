import { pageSize, type BinderPage } from '../session'

export const THUMB_WIDTH = 132
export const THUMB_MAX_HEIGHT = 300
export const ROW_CHROME = 36 // card padding/border, metadata and bottom gap

export function thumbnailGeometry(page: BinderPage, availableWidth: number) {
  const size = pageSize(page)
  const width = Number.isFinite(size.w) && size.w > 0 ? size.w : 612
  const height = Number.isFinite(size.h) && size.h > 0 ? size.h : 792
  const sheetWidth = Math.max(1, Math.min(THUMB_WIDTH, availableWidth - 10, THUMB_MAX_HEIGHT * width / height))
  const sheetHeight = Math.max(1, sheetWidth * height / width)
  return { sheetWidth, sheetHeight, slotHeight: Math.max(60, sheetHeight) }
}

export function thumbnailOffsets(pages: BinderPage[], availableWidth: number): number[] {
  const offsets = [0]
  for (const page of pages) {
    offsets.push(offsets[offsets.length - 1] + thumbnailGeometry(page, availableWidth).slotHeight + ROW_CHROME)
  }
  return offsets
}

export function thumbnailAt(offsets: number[], position: number): number {
  let lo = 0
  let hi = offsets.length - 1
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (offsets[mid + 1] <= position) lo = mid + 1
    else hi = mid
  }
  return Math.min(lo, offsets.length - 2)
}

export function thumbnailWindow(offsets: number[], scrollTop: number, viewportHeight: number, overscan = 3) {
  const count = offsets.length - 1
  if (!count) return { start: 0, end: 0, top: 0, bottom: 0 }
  const start = Math.max(0, thumbnailAt(offsets, scrollTop) - overscan)
  const end = Math.min(count, thumbnailAt(offsets, scrollTop + viewportHeight) + overscan + 1)
  return { start, end, top: offsets[start], bottom: offsets[count] - offsets[end] }
}
