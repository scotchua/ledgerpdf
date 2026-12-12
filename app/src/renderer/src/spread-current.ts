/**
 * Which page of a two-page spread row the reader is on.
 *
 * Both pages of a row share one top, so vertical position alone cannot tell
 * them apart: at high zoom only the left page may be on screen. Pick the page
 * with more of its width inside the viewport. On a tie keep the page that is
 * already current, so an explicit choice is not overridden; otherwise the
 * left page, which comes first in reading order.
 *
 * `shown` is the visible width in pixels of the left and right page.
 */
export function pickSpreadPage(
  shown: readonly [number, number],
  current: 'left' | 'right' | null
): 'left' | 'right' {
  const [left, right] = shown.map((value) => (Number.isFinite(value) && value > 0 ? value : 0))
  if (left > right) return 'left'
  if (right > left) return 'right'
  return current ?? 'left'
}
