import type { FormAuthorTabOrderMode } from './form-author'

export interface TabOrderItem {
  page_index: number
  rect: readonly [number, number, number, number]
  tab_index?: number
}

/** Row or column order on the displayed page, matching the engine's reading of /Tabs /R and /C. */
function visualOrder<T extends TabOrderItem>(items: T[], mode: 'row' | 'column'): T[] {
  const major = mode === 'row' ? 1 : 0
  const minor = 1 - major
  const centre = (item: T): number => item.rect[major] + item.rect[major + 2] / 2
  let remaining = [...items].sort((a, b) => centre(a) - centre(b) || a.rect[minor] - b.rect[minor])
  const ordered: T[] = []
  while (remaining.length) {
    const limit = remaining[0].rect[major] + remaining[0].rect[major + 2]
    ordered.push(...remaining.filter(item => centre(item) <= limit).sort((a, b) => a.rect[minor] - b.rect[minor]))
    remaining = remaining.filter(item => centre(item) > limit)
  }
  return ordered
}

/** Planned fields in the order the saved PDF will be tabbed: page by page, then the order on each page. */
export function inTabOrder<T extends TabOrderItem>(items: readonly T[], mode: FormAuthorTabOrderMode): T[] {
  const pages = [...new Set(items.map(item => item.page_index))].sort((a, b) => a - b)
  return pages.flatMap(page => {
    const here = items.filter(item => item.page_index === page)
    if (mode === 'row' || mode === 'column') return visualOrder(here, mode)
    const rank = (item: T): number => item.tab_index ?? Number.MAX_SAFE_INTEGER
    return here.sort((a, b) => rank(a) - rank(b))
  })
}
