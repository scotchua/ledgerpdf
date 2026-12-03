import { markToken, pageProvenance, type BinderPage, type Mark, type Session } from './session'

export interface MarkLocation {
  id: string
  pageId: string
  pageNumber: number
  pageContext: string
  token: string
  kind: string
  nx: number
  ny: number
  size: number
  context: string
  assetId?: string
  meaning?: string
}

export function markLocation(session: Session, mark: Mark, page: BinderPage, pageNumber: number): MarkLocation {
  const context = [mark.kind === 'graphic' ? mark.meaning : mark.text, mark.note, mark.author].filter(Boolean).join(' · ').slice(0, 160)
  return {
    id: mark.id, pageId: page.id, pageNumber, pageContext: pageProvenance(session, page),
    token: markToken(mark) ?? (mark.kind === 'date' ? 'date' : 'connector'),
    kind: mark.kind, nx: mark.nx, ny: mark.ny, size: mark.size, context,
    ...(mark.kind === 'graphic' ? { assetId: mark.assetId, meaning: mark.meaning } : {})
  }
}

/** One ordering and one token definition for the reviewer and the agent. */
export function markLocations(
  session: Session, token?: string, graphicFilter?: { assetId?: string; meaning?: string }
): MarkLocation[] {
  const pages = new Map(session.pages.map((page, index) => [page.id, { page, index }]))
  return (session.marks ?? []).flatMap((mark) => {
    const position = pages.get(mark.page)
    if (!position) return []
    if (graphicFilter && (mark.kind !== 'graphic' ||
        (graphicFilter.assetId !== undefined && mark.assetId !== graphicFilter.assetId) ||
        (graphicFilter.meaning !== undefined && mark.meaning !== graphicFilter.meaning))) return []
    const location = markLocation(session, mark, position.page, position.index + 1)
    return !token || token === location.token ? [location] : []
  }).sort((a, b) => a.pageNumber - b.pageNumber || a.ny - b.ny || a.nx - b.nx || a.id.localeCompare(b.id))
}

export function adjacentMark(items: MarkLocation[], selectedId: string | null, direction: -1 | 1): MarkLocation | null {
  if (!items.length) return null
  const index = items.findIndex((item) => item.id === selectedId)
  if (index < 0) return direction === 1 ? items[0] : items[items.length - 1]
  return items[(index + direction + items.length) % items.length]
}

/** Center the mark's normalized anchor in both axes, even when a page exceeds the viewport. */
export function markRevealTarget(input: {
  pageTop: number
  pageHeight: number
  pageLeft: number
  pageWidth: number
  nx: number
  ny: number
  viewportWidth: number
  viewportHeight: number
  contentWidth: number
  contentHeight: number
}): { top: number; left: number } {
  const clamp = (value: number, max: number): number => Math.min(Math.max(0, max), Math.max(0, value))
  return {
    top: clamp(input.pageTop + input.ny * input.pageHeight - input.viewportHeight * 0.48,
      input.contentHeight - input.viewportHeight),
    left: clamp(input.pageLeft + input.nx * input.pageWidth - input.viewportWidth * 0.5,
      input.contentWidth - input.viewportWidth)
  }
}
