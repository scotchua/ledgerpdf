/** Pure direct placement math for an Edit a copy image move. No DOM, no React. */
import { IMAGE_MOVE_MAX_PT, imageMoveProblem, isPageRect } from '../../shared/edit-copy'

type Rect = [number, number, number, number]

/** The visible page in PDF points, as the engine measured it. */
export interface PageSizePt { widthPt: number; heightPt: number }

/** Largest page side a PDF allows in default user units. */
export const MAX_PAGE_SIDE_PT = 14_400

/** The top-level page size pair of an image target listing. */
export type PageSized = { pageWidthPt?: unknown; pageHeightPt?: unknown }

/** Null unless the pair is complete and usable. */
function sizeOf(page: PageSized): PageSizePt | null {
  const { pageWidthPt, pageHeightPt } = page
  const usable = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= MAX_PAGE_SIDE_PT
  if (!usable(pageWidthPt) || !usable(pageHeightPt)) return null
  return { widthPt: pageWidthPt, heightPt: pageHeightPt }
}

/**
 * The page size placement may use for `selected`, or null. The size comes only from the
 * listing's top-level pair; a missing, partial or unusable pair, or a selected use that is
 * not fully on the page, disables placement.
 */
export function placementPageSize(selected: { rect: unknown }, page: PageSized): PageSizePt | null {
  if (!isPageRect(selected.rect)) return null
  return sizeOf(page)
}

/**
 * The page size pair to keep after loading another window of the same page. It survives only
 * when both windows carry the same complete, usable pair. Anything else (missing, partial,
 * unusable or disagreeing) clears both, which disables placement and leaves ordinary image
 * edits alone.
 */
export function continuedPageSize(prior: PageSized, next: PageSized):
  { pageWidthPt: number; pageHeightPt: number } | { pageWidthPt: undefined; pageHeightPt: undefined } {
  const before = sizeOf(prior), after = sizeOf(next)
  if (!before || !after || before.widthPt !== after.widthPt || before.heightPt !== after.heightPt)
    return { pageWidthPt: undefined, pageHeightPt: undefined }
  return { pageWidthPt: before.widthPt, pageHeightPt: before.heightPt }
}

/**
 * True when the displayed page raster has the page's own shape. Raster pixels are never points;
 * this only confirms the picture is that page, allowing a pixel of rounding per side.
 */
export function displayedPageMatches(naturalWidth: number, naturalHeight: number, size: PageSizePt): boolean {
  if (![naturalWidth, naturalHeight].every((value) => Number.isFinite(value) && value > 0)) return false
  const expectedHeight = naturalWidth * size.heightPt / size.widthPt
  return Math.abs(naturalHeight - expectedHeight) <= 1.5 + expectedHeight * 0.005
}

function hundredths(value: number): number {
  return Math.round(value * 100) / 100 + 0
}

/**
 * Where `rect` lands after moving `dxPt` right and `dyPt` down, or null when any part would
 * leave the visible page. Nothing is clamped.
 */
export function placedRect(rect: Rect, size: PageSizePt, dxPt: number, dyPt: number): Rect | null {
  if (!isPageRect(rect) || ![dxPt, dyPt].every(Number.isFinite)) return null
  const dx = dxPt / size.widthPt, dy = dyPt / size.heightPt
  const moved: Rect = [rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy]
  const slack = 1e-6
  if (moved[0] < -slack || moved[1] < -slack || moved[2] > 1 + slack || moved[3] > 1 + slack) return null
  return moved
}

/**
 * The move that centers `rect` on the point (`x`, `y`) of a displayed page `width` by `height`
 * (any display unit, measured against the shown page image). Distances are page points,
 * positive right and down, rounded to hundredths. Out-of-range results are reported, not clamped.
 */
export function placementMove(rect: Rect, size: PageSizePt, x: number, y: number, width: number, height: number):
  { dxPt: number; dyPt: number } | { problem: string } {
  if (!isPageRect(rect)) return { problem: 'The selected image use could not be located on the page.' }
  if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0 ||
      x < 0 || y < 0 || x > width || y > height)
    return { problem: 'Click or tap inside the displayed page.' }
  const dxPt = hundredths(x / width * size.widthPt - (rect[0] + rect[2]) / 2 * size.widthPt)
  const dyPt = hundredths(y / height * size.heightPt - (rect[1] + rect[3]) / 2 * size.heightPt)
  if (dxPt === 0 && dyPt === 0) return { problem: 'The image is already centered there. Choose a different spot.' }
  const problem = imageMoveProblem(dxPt, dyPt)
  if (problem) return { problem }
  if (!placedRect(rect, size, dxPt, dyPt))
    return { problem: 'Centering the image there would put part of it off the visible page. Choose a spot farther from the edge.' }
  return { dxPt, dyPt }
}

/** Which axes an "Align to visible page" action centers. */
export type CenterAxis = 'x' | 'y' | 'both'

/**
 * The distance(s) from the original position that put the center of `rect` at the center of the
 * visible page, for the requested axes only. Distances are page points, positive right and down,
 * rounded to hundredths exactly as direct placement rounds them. Zero is allowed (already centered
 * on that axis) and never negative zero. A result beyond the move limit or off the visible page is
 * reported, never clamped.
 */
export function centeringMove(rect: Rect, size: PageSizePt, axis: CenterAxis):
  { dxPt?: number; dyPt?: number } | { problem: string } {
  if (!isPageRect(rect)) return { problem: 'The selected image use could not be located on the page.' }
  if (![size.widthPt, size.heightPt].every((value) => Number.isFinite(value) && value > 0 && value <= MAX_PAGE_SIDE_PT))
    return { problem: 'This page’s size in points could not be confirmed.' }
  const result: { dxPt?: number; dyPt?: number } = {}
  if (axis !== 'y') result.dxPt = hundredths(size.widthPt / 2 - (rect[0] + rect[2]) / 2 * size.widthPt)
  if (axis !== 'x') result.dyPt = hundredths(size.heightPt / 2 - (rect[1] + rect[3]) / 2 * size.heightPt)
  for (const [value, ways] of [[result.dxPt, 'left or right'], [result.dyPt, 'up or down']] as const) {
    if (value !== undefined && Math.abs(value) > IMAGE_MOVE_MAX_PT)
      return { problem: `Centering needs ${Math.abs(value).toLocaleString(undefined, { maximumFractionDigits: 2 })} points ${ways}, ` +
        `more than the ${IMAGE_MOVE_MAX_PT} point (20 inch) move limit.` }
  }
  if (!placedRect(rect, size, result.dxPt ?? 0, result.dyPt ?? 0))
    return { problem: 'Centering would put part of the image off the visible page after rounding to hundredths of a point.' }
  return result
}
