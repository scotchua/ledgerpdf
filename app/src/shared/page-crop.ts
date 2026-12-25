/**
 * The one place that knows how a cropped binder page relates to its source page.
 *
 * A crop is the kept rectangle, `[left, top, right, bottom]`, as fractions of the page as its
 * source displays it: the source's own /Rotate applied, the binder's extra turn not applied. It is
 * always measured from the uncropped page, so cropping twice never compounds.
 *
 * Three spaces are involved:
 *  - source space: the page as its source displays it. The engine reports words and comments here.
 *  - turned space: source space after the binder's extra turn, still uncropped.
 *  - page space: what the person sees, turned and cropped. Marks, tapes and links live here.
 */
export type PageCrop = [number, number, number, number]
export type NormalizedRect = [number, number, number, number]
type Turned = { rotate?: number; crop?: PageCrop }

/** At least this many points must stay visible each way, as in the engine's crop_page.py. */
export const CROP_MIN_VISIBLE_POINTS = 1
/** Edges this close to the page edge are the page edge: crops come from rounded point margins. */
const EDGE = 1e-9

export function isPageCrop(value: unknown): value is PageCrop {
  return Array.isArray(value) && value.length === 4 &&
    value.every((edge) => typeof edge === 'number' && Number.isFinite(edge) && edge >= 0 && edge <= 1) &&
    value[0] < value[2] && value[1] < value[3]
}

/** A crop that keeps the whole page is no crop. */
export function isWholePage(crop: PageCrop): boolean {
  return crop[0] <= EDGE && crop[1] <= EDGE && crop[2] >= 1 - EDGE && crop[3] >= 1 - EDGE
}

/** Why a crop cannot be used on a page of this source-displayed size, or undefined when it can. */
export function cropError(crop: unknown, size: { w: number; h: number }): string | undefined {
  if (!isPageCrop(crop)) return 'The crop area is not valid.'
  if ((crop[2] - crop[0]) * size.w < CROP_MIN_VISIBLE_POINTS - 1e-6 ||
      (crop[3] - crop[1]) * size.h < CROP_MIN_VISIBLE_POINTS - 1e-6) {
    return 'Leave at least one visible point in each direction.'
  }
  return undefined
}

function quarter(degrees: number | undefined): 0 | 90 | 180 | 270 {
  return ((((degrees ?? 0) % 360) + 360) % 360) as 0 | 90 | 180 | 270
}

/** Clockwise turn of a normalized point, the same turn `rotateVisual` applies. */
export function turnPoint(x: number, y: number, degrees: number | undefined): [number, number] {
  const turn = quarter(degrees)
  if (turn === 90) return [1 - y, x]
  if (turn === 180) return [1 - x, 1 - y]
  if (turn === 270) return [y, 1 - x]
  return [x, y]
}

function boxOf(a: readonly [number, number], b: readonly [number, number]): NormalizedRect {
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])]
}

export function turnRect(rect: readonly number[], degrees: number | undefined): NormalizedRect {
  return boxOf(turnPoint(rect[0], rect[1], degrees), turnPoint(rect[2], rect[3], degrees))
}

/** The kept rectangle in turned space. */
export function cropInTurnedSpace(page: Turned): NormalizedRect {
  return page.crop ? turnRect(page.crop, page.rotate) : [0, 0, 1, 1]
}

/** Turned space to page space. Points in the hidden part land outside 0 to 1. */
export function turnedToPage(x: number, y: number, page: Turned): [number, number] {
  if (!page.crop) return [x, y]
  const [left, top, right, bottom] = cropInTurnedSpace(page)
  return [(x - left) / (right - left), (y - top) / (bottom - top)]
}

export function pageToTurned(x: number, y: number, page: Turned): [number, number] {
  if (!page.crop) return [x, y]
  const [left, top, right, bottom] = cropInTurnedSpace(page)
  return [left + x * (right - left), top + y * (bottom - top)]
}

export function sourceToPage(x: number, y: number, page: Turned): [number, number] {
  const [tx, ty] = turnPoint(x, y, page.rotate)
  return turnedToPage(tx, ty, page)
}

export function pageToSource(x: number, y: number, page: Turned): [number, number] {
  const [tx, ty] = pageToTurned(x, y, page)
  return turnPoint(tx, ty, -(page.rotate ?? 0))
}

export function sourceRectToPage(rect: readonly number[], page: Turned): NormalizedRect {
  return boxOf(sourceToPage(rect[0], rect[1], page), sourceToPage(rect[2], rect[3], page))
}

/** The part of a page-space rectangle that shows, or null when none of it does. */
export function visiblePart(rect: readonly number[]): NormalizedRect | null {
  const shown: NormalizedRect = [Math.max(0, rect[0]), Math.max(0, rect[1]), Math.min(1, rect[2]), Math.min(1, rect[3])]
  return shown[0] < shown[2] && shown[1] < shown[3] ? shown : null
}

/** Whether a page-space rectangle lies wholly on the page, allowing for rounding. */
export function whollyVisible(rect: readonly number[], slack = 1e-6): boolean {
  return rect[0] >= -slack && rect[1] >= -slack && rect[2] <= 1 + slack && rect[3] <= 1 + slack
}

/** The crop part of a cache key or identity. Empty for an uncropped page, so old keys are unchanged. */
export function cropKey(crop: PageCrop | undefined): string {
  return crop ? `:crop ${crop.join(',')}` : ''
}

export function sameCrop(a: PageCrop | undefined, b: PageCrop | undefined): boolean {
  return a === b || (!!a && !!b && a.every((edge, i) => edge === b[i]))
}

type Evidenced = Turned & { evidenceOrigin?: { kept?: PageCrop } }

/**
 * The part of the original page that a binder page shows now, as fractions of the original turned
 * the way the page is seen. It joins a crop already saved into the page's file (`kept`) with the
 * binder's own. Undefined when the whole original shows, so an uncropped page is untouched.
 */
export function evidenceFrame(page: Evidenced): PageCrop | undefined {
  const kept = page.evidenceOrigin?.kept
  if (!kept && !page.crop) return undefined
  return within(cropInTurnedSpace(page), kept ? turnRect(kept, page.rotate) : [0, 0, 1, 1])
}

/** A page-space rectangle on the original page, turned the way the page is seen. */
export function pageRectToEvidence(rect: readonly number[], page: Evidenced): NormalizedRect {
  return within(rect, evidenceFrame(page) ?? [0, 0, 1, 1])
}

/** A rectangle given as fractions of `frame`, in the space `frame` is given in. */
function within(rect: readonly number[], frame: readonly number[]): NormalizedRect {
  const w = frame[2] - frame[0]
  const h = frame[3] - frame[1]
  return [frame[0] + rect[0] * w, frame[1] + rect[1] * h, frame[0] + rect[2] * w, frame[1] + rect[3] * h]
}

export type CropMargins = { left: number; top: number; right: number; bottom: number }

/** Margins in points, as the page is seen now (turned), to a stored crop. Not a valid crop when they cross. */
export function cropFromMargins(margins: CropMargins, source: { w: number; h: number }, rotate: number | undefined): PageCrop {
  const sideways = quarter(rotate) % 180 !== 0
  const w = sideways ? source.h : source.w
  const h = sideways ? source.w : source.h
  const turned: NormalizedRect = [margins.left / w, margins.top / h, 1 - margins.right / w, 1 - margins.bottom / h]
  // Margins that meet or cross leave nothing. Turning would reorder the edges into a real rectangle.
  if (turned[0] >= turned[2] || turned[1] >= turned[3]) return turned
  return turnRect(turned, -(rotate ?? 0))
}

export function marginsFromCrop(crop: PageCrop | undefined, source: { w: number; h: number }, rotate: number | undefined): CropMargins {
  const sideways = quarter(rotate) % 180 !== 0
  const w = sideways ? source.h : source.w
  const h = sideways ? source.w : source.h
  const [left, top, right, bottom] = crop ? turnRect(crop, rotate) : [0, 0, 1, 1]
  const points = (value: number): number => Math.max(0, Math.round(value * 1000) / 1000)
  return { left: points(left * w), top: points(top * h), right: points((1 - right) * w), bottom: points((1 - bottom) * h) }
}

/** The pages (0-based) that the engine's `clean_copy` reports as shown whole again. */
export function uncroppedPages(result: unknown): number[] {
  const pages = (result as { uncropped_pages?: unknown } | null | undefined)?.uncropped_pages
  return Array.isArray(pages) ? pages.filter((page): page is number => Number.isSafeInteger(page) && page >= 0) : []
}
