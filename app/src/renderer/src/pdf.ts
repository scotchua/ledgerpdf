/**
 * PDF.js render layer. Rendering ONLY — the engine remains the source of truth
 * for anything written to disk (canonical spec). Nothing here mutates a PDF.
 */

import * as pdfjs from 'pdfjs-dist'
import type { PageViewport, PDFDocumentProxy, PDFPageProxy } from 'pdfjs-dist'
import { cropInTurnedSpace, cropKey, turnedToPage, visiblePart, type PageCrop } from '../../shared/page-crop'
import { imageLayout, type SourceKind } from './session'
import { ThumbnailRenderer } from './thumbnail-renderer'

/**
 * Runtime-relative asset base so it resolves under both the dev server and the
 * packaged ledgerpdf:// origin. Copied in by scripts/copy-pdfjs-assets.mjs.
 */
const ASSETS = new URL('./pdfjs/', document.baseURI).href

// The worker comes from that same tree rather than from node_modules. A
// `?url` import of it resolved in dev to a localhost/@fs URL tied to one dev
// server: kill or restart that server and PDF.js reports "Setting up fake
// worker failed" and renders nothing, while the packaged build was fine —
// a dev/prod divergence that hid the failure until someone hit it.
pdfjs.GlobalWorkerOptions.workerSrc = `${ASSETS}pdf.worker.min.mjs`

/** Decoders and font data that real (scanned) tax PDFs need. */
const DOC_OPTS = {
  // LedgerPDF renders pages and its own annotation UI; PDF-embedded JavaScript
  // has no product purpose. Keep it off even when PDF.js defaults change.
  enableScripting: false,
  isEvalSupported: false,
  wasmUrl: `${ASSETS}wasm/`, // JBIG2 + JPEG2000 — common in scans
  cMapUrl: `${ASSETS}cmaps/`,
  cMapPacked: true,
  standardFontDataUrl: `${ASSETS}standard_fonts/`,
  iccUrl: `${ASSETS}iccs/`
} as const

const docs = new Map<string, Promise<PDFDocumentProxy>>()
const bitmaps = new Map<string, Promise<ImageBitmap>>()
const thumbnails = new ThumbnailRenderer()

/** Load (and cache) a source document by its session source id. */
export function getDoc(sourceId: string, filePath: string): Promise<PDFDocumentProxy> {
  const key = JSON.stringify(sourceId) + ':' + filePath
  let existing = docs.get(key)
  if (!existing) {
    existing = (async () => {
      const bytes = await window.wpt.readSource(filePath)
      // Copy: pdf.js takes ownership of the buffer it is handed.
      return pdfjs.getDocument({ ...DOC_OPTS, data: new Uint8Array(bytes) }).promise
    })()
    docs.set(key, existing)
    // A failed load must not be remembered: a transient read failure (an
    // antivirus scan holding the file, a sync client mid-write) would
    // otherwise be permanent for the rest of the session.
    existing.catch(() => {
      if (docs.get(key) === existing) docs.delete(key)
    })
  }
  return existing
}

/**
 * Load (and cache) an image source, EXIF rotation already applied.
 *
 * `imageOrientation: 'from-image'` is what keeps a phone photo of a receipt the
 * right way up — and it matches the engine, which honours the same EXIF tag
 * through the exported page's /Rotate.
 */
function getBitmap(sourceId: string, filePath: string): Promise<ImageBitmap> {
  const key = JSON.stringify(sourceId) + ':' + filePath
  let existing = bitmaps.get(key)
  if (!existing) {
    existing = (async () => {
      const bytes = await window.wpt.readSource(filePath)
      const blob = new Blob([new Uint8Array(bytes)])
      return createImageBitmap(blob, { imageOrientation: 'from-image' })
    })()
    bitmaps.set(key, existing)
    existing.catch(() => {
      if (bitmaps.get(key) === existing) bitmaps.delete(key)
    })
  }
  return existing
}

export function forgetDoc(sourceId: string): void {
  // Release the worker-side document too; deleting the map entry alone kept
  // every binder ever opened in this window alive in the pdf.js worker.
  thumbnails.forget(sourceId)
  const prefix = JSON.stringify(sourceId) + ':'
  for (const [key, doc] of docs) {
    if (!key.startsWith(prefix)) continue
    docs.delete(key)
    doc.then(d => d.loadingTask.destroy()).catch(() => {})
  }
  for (const [key, bitmap] of bitmaps) {
    if (!key.startsWith(prefix)) continue
    bitmaps.delete(key)
    bitmap.then(b => b.close()).catch(() => {})
  }
  // Link hit regions are keyed by source id as well. Reopened binders reuse
  // the id `binder`, so without this binder B showed binder A's links.
  for (const key of [...linkCache.keys()]) {
    if (key.startsWith(`${sourceId}:`)) linkCache.delete(key)
  }
}

// ------------------------------------------------------------------- images

/**
 * Paint an image page onto a canvas at `zoom` CSS pixels per point, including
 * the user's rotation delta and crop. Returns the displayed page size in points.
 */
function paintImage(
  canvas: HTMLCanvasElement,
  bmp: ImageBitmap,
  rotate: number,
  zoom: number,
  dpr: number,
  crop?: PageCrop
): { dispW: number; dispH: number } {
  const L = imageLayout(bmp.width, bmp.height)
  const rot = (((rotate % 360) + 360) % 360) as 0 | 90 | 180 | 270
  const quarter = rot === 90 || rot === 270
  const wholeW = quarter ? L.pageH : L.pageW
  const wholeH = quarter ? L.pageW : L.pageH
  const [left, top, right, bottom] = cropInTurnedSpace({ rotate, crop })
  const dispW = wholeW * (right - left)
  const dispH = wholeH * (bottom - top)

  const S = zoom * dpr
  // The hidden part is painted off the canvas.
  const ox = left * wholeW * S
  const oy = top * wholeH * S
  canvas.width = Math.ceil(dispW * S)
  canvas.height = Math.ceil(dispH * S)
  canvas.style.width = `${Math.ceil(dispW * zoom)}px`
  canvas.style.height = `${Math.ceil(dispH * zoom)}px`

  const ctx = canvas.getContext('2d')
  if (!ctx) return { dispW, dispH }
  // Map unrotated page space onto the (possibly rotated) canvas.
  if (rot === 90) ctx.setTransform(0, S, -S, 0, L.pageH * S - ox, -oy)
  else if (rot === 180) ctx.setTransform(-S, 0, 0, -S, L.pageW * S - ox, L.pageH * S - oy)
  else if (rot === 270) ctx.setTransform(0, -S, S, 0, -ox, L.pageW * S - oy)
  else ctx.setTransform(S, 0, 0, S, -ox, -oy)

  // The exported page is a white sheet with the image on it — draw the sheet.
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, L.pageW, L.pageH)
  ctx.drawImage(bmp, L.x, L.y, L.w, L.h)
  ctx.setTransform(1, 0, 0, 1, 0, 0)
  return { dispW, dispH }
}

/**
 * Total display rotation = the page's own /Rotate plus the user's delta.
 * pdf.js `rotation` REPLACES the intrinsic rotation, so it must be summed here.
 */
function totalRotation(intrinsic: number, delta: number): number {
  return (((intrinsic + delta) % 360) + 360) % 360
}

/** The visible size of a page whose whole displayed size is `width` x `height`. */
function croppedSize(width: number, height: number, rotate: number, crop?: PageCrop): { width: number; height: number } {
  const [left, top, right, bottom] = cropInTurnedSpace({ rotate, crop })
  return { width: width * (right - left), height: height * (bottom - top) }
}

/** A viewport for the visible part of a page: the hidden part falls outside a canvas of `width` x `height`. */
function croppedViewport(
  page: PDFPageProxy, scale: number, rotation: number, rotate: number, crop?: PageCrop
): { viewport: PageViewport; width: number; height: number } {
  // pdf.js enlarges a page by its UserUnit. The binder measures pages without it.
  scale /= page.userUnit || 1
  const whole = page.getViewport({ scale, rotation })
  if (!crop) return { viewport: whole, width: whole.width, height: whole.height }
  const [left, top] = cropInTurnedSpace({ rotate, crop })
  return {
    viewport: page.getViewport({ scale, rotation, offsetX: -left * whole.width, offsetY: -top * whole.height }),
    ...croppedSize(whole.width, whole.height, rotate, crop)
  }
}

/** Small cached thumbnail as a data URL. */
export async function renderThumb(
  sourceId: string,
  filePath: string,
  index: number,
  rotate: number,
  cssWidth = 132,
  kind: SourceKind = 'pdf',
  signal: AbortSignal = new AbortController().signal,
  crop?: PageCrop
): Promise<string> {
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const key = JSON.stringify([sourceId, filePath, kind, index, rotate, cssWidth, dpr, ...(crop ? [crop] : [])])
  return thumbnails.request(sourceId, key, signal, async (active) => {
    function scaleFor(width: number, height: number): number {
      if (![width, height, cssWidth].every(value => Number.isFinite(value) && value > 0))
        throw new Error('Invalid thumbnail dimensions')
      // A tall receipt or engineering drawing must also fit a bounded canvas.
      return Math.min(cssWidth * dpr / width, 768 / Math.max(width, height))
    }

    const canvas = document.createElement('canvas')
    if (kind === 'image') {
      const bmp = await getBitmap(sourceId, filePath)
      active.throwIfAborted()
      const layout = imageLayout(bmp.width, bmp.height)
      const quarter = rotate % 180 !== 0
      const shown = croppedSize(quarter ? layout.pageH : layout.pageW, quarter ? layout.pageW : layout.pageH, rotate, crop)
      paintImage(canvas, bmp, rotate, scaleFor(shown.width, shown.height) / dpr, dpr, crop)
    } else {
      const doc = await getDoc(sourceId, filePath)
      active.throwIfAborted()
      const page = await doc.getPage(index + 1)
      active.throwIfAborted()
      const rotation = totalRotation(page.rotate, rotate)
      const base = croppedViewport(page, 1, rotation, rotate, crop)
      const { viewport, width, height } = croppedViewport(page, scaleFor(base.width, base.height), rotation, rotate, crop)
      canvas.width = Math.ceil(width)
      canvas.height = Math.ceil(height)
      const ctx = canvas.getContext('2d')
      if (!ctx) throw new Error('no 2d context')
      const task = page.render({ canvasContext: ctx, viewport, canvas })
      const cancel = (): void => task.cancel()
      active.addEventListener('abort', cancel, { once: true })
      try {
        await task.promise
      } finally {
        active.removeEventListener('abort', cancel)
      }
    }
    active.throwIfAborted()
    return canvas.toDataURL('image/png')
  })
}

/**
 * In-flight render per canvas. pdf.js throws "Cannot use the same canvas during
 * multiple render() operations" if two renders overlap — which happens easily
 * when a resize and a page change land together. Cancelling here keeps that
 * concern out of every component.
 */
const inFlight = new WeakMap<HTMLCanvasElement, { cancel: () => void }>()

/**
 * How big to draw the page.
 *  - `fitWidth` / `fitPage` — scale to the given viewport box
 *  - `scale` — absolute zoom, where 1 = 100% (one PDF point per CSS pixel)
 */
export type Sizing =
  | { mode: 'fitWidth'; boxW: number }
  | { mode: 'fitPage'; boxW: number; boxH: number }
  | { mode: 'scale'; factor: number }

/** Render one page into a canvas at fit-width for the main view. */
export async function renderInto(
  canvas: HTMLCanvasElement,
  sourceId: string,
  filePath: string,
  index: number,
  rotate: number,
  sizing: Sizing,
  kind: SourceKind = 'pdf',
  crop?: PageCrop
): Promise<number> {
  inFlight.get(canvas)?.cancel()

  if (kind === 'image') {
    const bmp = await getBitmap(sourceId, filePath)
    const L = imageLayout(bmp.width, bmp.height)
    const quarter = rotate % 180 !== 0
    const { width: baseW, height: baseH } = croppedSize(
      quarter ? L.pageH : L.pageW, quarter ? L.pageW : L.pageH, rotate, crop)
    const zoom =
      sizing.mode === 'scale'
        ? sizing.factor
        : sizing.mode === 'fitWidth'
          ? sizing.boxW / baseW
          : Math.min(sizing.boxW / baseW, sizing.boxH / baseH)
    paintImage(canvas, bmp, rotate, zoom, Math.min(window.devicePixelRatio || 1, 2), crop)
    return zoom
  }

  const doc = await getDoc(sourceId, filePath)
  const page = await doc.getPage(index + 1)
  const rotation = totalRotation(page.rotate, rotate)
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const base = croppedViewport(page, 1, rotation, rotate, crop)

  // Effective zoom: 1 = 100% (one PDF point per CSS pixel).
  const zoom =
    sizing.mode === 'scale'
      ? sizing.factor
      : sizing.mode === 'fitWidth'
        ? sizing.boxW / base.width
        : Math.min(sizing.boxW / base.width, sizing.boxH / base.height)

  const { viewport, width, height } = croppedViewport(page, zoom * dpr, rotation, rotate, crop)

  canvas.width = Math.ceil(width)
  canvas.height = Math.ceil(height)
  canvas.style.width = `${Math.ceil(base.width * zoom)}px`
  canvas.style.height = `${Math.ceil(base.height * zoom)}px`
  const ctx = canvas.getContext('2d')
  if (!ctx) return zoom
  ctx.clearRect(0, 0, canvas.width, canvas.height)

  // A newer render may have started while we awaited the page.
  inFlight.get(canvas)?.cancel()
  const task = page.render({ canvasContext: ctx, viewport, canvas })
  inFlight.set(canvas, task)
  try {
    await task.promise
  } catch (err) {
    // Cancellation is expected and not an error worth surfacing.
    if ((err as { name?: string })?.name !== 'RenderingCancelledException') throw err
  } finally {
    if (inFlight.get(canvas) === task) inFlight.delete(canvas)
  }
  return zoom
}

/**
 * A link annotation on a source page, in NORMALIZED DISPLAY space.
 *
 * Same coordinate convention as marks and shapes — nx/ny 0→1, y from the TOP —
 * so a hit region lands on the ink at every zoom and rotation without the
 * caller doing any PDF-space arithmetic.
 */
export type PageLink = {
  /** Display-space box, normalized. */
  nx: number
  ny: number
  nx2: number
  ny2: number
  /** Target page INDEX inside the same source document, when internal. */
  toIndex: number | null
  /** Target URL, when the link points out of the document. */
  url: string | null
}

const linkCache = new Map<string, Promise<PageLink[]>>()

/**
 * The link annotations on one source page.
 *
 * Read from the PDF rather than from the session: an imported binder inherits
 * whatever links its sources carried, and those are the ones a preparer expects
 * to work. Nothing here mutates the document.
 *
 * Geometry via `convertToViewportRectangle` on a scale-1 viewport, which is the
 * same transform `renderInto` paints through — so it already accounts for the
 * page's own /Rotate, the user's rotation delta, and a CropBox that differs
 * from the MediaBox. Doing this arithmetic by hand is how a hit region ends up
 * mirrored on a rotated page, which is the trap the OCR work hit. A crop is
 * applied last: a link in the hidden part is left out, one at its edge is cut.
 */
export function pageLinks(
  sourceId: string,
  filePath: string,
  index: number,
  rotate: number,
  kind: SourceKind = 'pdf',
  crop?: PageCrop
): Promise<PageLink[]> {
  // Images carry no annotations, and a spreadsheet's pages do not exist until
  // export — asking either for links would load a document for nothing.
  if (kind !== 'pdf') return Promise.resolve([])
  const key = `${sourceId}:${index}:${rotate}${cropKey(crop)}`
  let existing = linkCache.get(key)
  if (existing) return existing
  existing = (async () => {
    const doc = await getDoc(sourceId, filePath)
    const page = await doc.getPage(index + 1)
    const rotation = totalRotation(page.rotate, rotate)
    const base = page.getViewport({ scale: 1, rotation })
    const annots = await page.getAnnotations({ intent: 'display' })
    const out: PageLink[] = []
    for (const a of annots as Array<Record<string, unknown>>) {
      if (a.subtype !== 'Link') continue
      const rect = a.rect as number[] | undefined
      if (!rect || rect.length < 4) continue
      // Both corners through convertToViewportPoint rather than the rectangle
      // helper: this pdf.js version does not declare the latter, and casting to
      // reach it would trade a compile-time check for nothing — two points carry
      // the same transform.
      const [x1, y1] = base.convertToViewportPoint(rect[0], rect[1]) as number[]
      const [x2, y2] = base.convertToViewportPoint(rect[2], rect[3]) as number[]
      const near = turnedToPage(Math.min(x1, x2) / base.width, Math.min(y1, y2) / base.height, { rotate, crop })
      const far = turnedToPage(Math.max(x1, x2) / base.width, Math.max(y1, y2) / base.height, { rotate, crop })
      const shown = crop ? visiblePart([...near, ...far]) : [...near, ...far]
      if (!shown) continue
      const [nx, ny, nx2, ny2] = shown
      // A zero-area link is unclickable and usually a generator artefact.
      if (nx2 - nx <= 0 || ny2 - ny <= 0) continue

      let toIndex: number | null = null
      // `dest` is either an explicit array or the NAME of one, and only the
      // document can resolve a name. Both forms start with a page reference.
      let dest = a.dest as unknown
      if (typeof dest === 'string') dest = await doc.getDestination(dest)
      if (Array.isArray(dest) && dest.length > 0) {
        try {
          toIndex = await doc.getPageIndex(dest[0] as never)
        } catch {
          // A destination that no longer resolves is a broken link, not a crash.
          toIndex = null
        }
      }
      out.push({
        nx,
        ny,
        nx2,
        ny2,
        toIndex,
        url: typeof a.url === 'string' ? a.url : null
      })
    }
    return out
  })()
  linkCache.set(key, existing)
  existing.catch(() => {
    if (linkCache.get(key) === existing) linkCache.delete(key)
  })
  return existing
}
