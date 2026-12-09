/**
 * The accessible description for the numeric count beside "Review binder".
 *
 * The visible badge is only the number. This is what a screen reader and the
 * tooltip say, so the one place the full meaning lives is the Review Center
 * itself and this sentence points there. `count` is App's existing
 * `openReviewCount` (flagged pages, pending compilation items and open footing
 * exceptions), so the badge cannot disagree with the touch Review button or the
 * status bar.
 */
export function reviewCountDescription(count: number): string {
  const open = Number.isFinite(count) && count > 0 ? Math.floor(count) : 0
  if (open === 0) return 'No open review items. Open Review binder to see coverage and status.'
  if (open === 1) return '1 open review item. Open Review binder to see it.'
  return `${open} open review items. Open Review binder to see them.`
}
