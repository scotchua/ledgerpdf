/** Pure direct placement math for an Edit a copy image move. No DOM, no React. */
import { imageMoveProblem, isPageRect } from '../../shared/edit-copy'

type Rect = [number, number, number, number]

/** The visible page in PDF points, as the engine measured it. */
export interface PageSizePt { widthPt: number; heightPt: number }

/** Largest page side a PDF allows in default user units. */
export const MAX_PAGE_SIDE_PT = 14_400

type Sized = { rect: Rect; pageWidthPt?: unknown; pageHeightPt?: unknown }

/** Undefined when the engine sent no size; null when what it sent is unusable. */
function sizeOf(target: Sized): PageSizePt | null | undefined {
  const { pageWidthPt, pageHeightPt } = target
  if (pageWidthPt === undefined && pageHeightPt === undefined) return undefined
  const usable = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= MAX_PAGE_SIDE_PT
  if (!usable(pageWidthPt) || !usable(pageHeightPt)) return null
  return { widthPt: pageWidthPt, heightPt: pageHeightPt }
}

/**
 * The page size placement may use for `selected`, or null. Every loaded use on the page must
 * carry the same complete size; a missing, partial or disagreeing size disables placement.
 */
export function placementPageSize(selected: Sized, all: readonly Sized[]): PageSizePt | null {
  if (!isPageRect(selected.rect)) return null
  const own = sizeOf(selected)
  if (!own) return null
  for (const other of all) {
    const size = sizeOf(other)
    if (!size || size.widthPt !== own.widthPt || size.heightPt !== own.heightPt) return null
  }
  return own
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
