import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import type { TapeEvidenceOrigin } from '../tape-evidence-origin'
import type { MarkLocation } from '../mark-navigation'
import { markRevealTarget } from '../mark-navigation'
import type { BinderFindHit } from '../useBinderFind'
import type { BinderComment } from '../useBinderComments'
import {
  formatBinderPageLabel,
  marksOnPage,
  pageProvenance,
  pageSize,
  shapesOnPage,
  sourceOf,
  tapesOnPage,
  type BinderPage,
  type Session,
  type Shape,
  type TapeOp,
  type TapeSource,
  type ToolKind
} from '../session'
import { pageToTurned, turnedToPage, type PageCrop } from '../../../shared/page-crop'
import { renderInto } from '../pdf'
import { MarkLayer } from './MarkLayer'
import { TapeLayer } from './TapeLayer'
import { ShapeLayer } from './ShapeLayer'
import { MOD } from '../key-labels'
import { LinkLayer } from './LinkLayer'
import { ReadingRuler } from './ReadingRuler'
import { pickSpreadPage } from '../spread-current'

/**
 * The binder, as one continuously scrolling column of pages.
 *
 * Every page gets a slot laid out from its recorded size, but only pages near
 * the viewport actually render — a 62-page master file cannot hold 62 live
 * canvases, and a scroller that renders everything stalls the moment a real
 * file is opened. Slots keep their height whether or not their canvas exists,
 * so scrolling past unrendered pages never reflows the column under the cursor.
 *
 * Each page carries its OWN annotation layers, sized to its own canvas. That is
 * what preserves the invariant everything else depends on: coordinates are
 * normalized per page, so what you place is what exports.
 */

type Zoom = { mode: 'fitWidth' } | { mode: 'fitPage' } | { mode: 'scale'; factor: number }

const STEPS = [0.25, 0.33, 0.5, 0.67, 0.75, 1, 1.25, 1.5, 2, 3, 4, 6, 8]
const PAD = 40
/** Gap between pages, CSS pixels. */
const GAP = 16
/** How far beyond the viewport to keep canvases alive, in viewport heights. */
const OVERSCAN = 0.6

type RulerPin = {
  documentId: string
  pageId: string
  /** Coordinates in the page's imported display orientation, before its user rotation. */
  axis: 'x' | 'y'
  fraction: number
  rotationAtPin: number
}

function quarterTurn(rotate: number): 0 | 90 | 180 | 270 {
  return ((((rotate % 360) + 360) % 360) / 90 * 90) as 0 | 90 | 180 | 270
}

/**
 * Convert a stable physical line into the page as it is seen now. On a cropped
 * page a line in the hidden part comes back outside 0 to 1.
 */
function displayedPin(pin: RulerPin, page: { rotate: number; crop?: PageCrop }): { axis: 'x' | 'y'; fraction: number } {
  const { axis, fraction } = turnedPin(pin, page.rotate)
  const [x, y] = turnedToPage(fraction, fraction, page)
  return { axis, fraction: axis === 'x' ? x : y }
}

function turnedPin(pin: RulerPin, rotate: number): { axis: 'x' | 'y'; fraction: number } {
  switch (quarterTurn(rotate)) {
    case 90: return pin.axis === 'y'
      ? { axis: 'x', fraction: 1 - pin.fraction } : { axis: 'y', fraction: pin.fraction }
    case 180: return { axis: pin.axis, fraction: 1 - pin.fraction }
    case 270: return pin.axis === 'y'
      ? { axis: 'x', fraction: pin.fraction } : { axis: 'y', fraction: 1 - pin.fraction }
    default: return { axis: pin.axis, fraction: pin.fraction }
  }
}

function stepFrom(current: number, dir: 1 | -1): number {
  if (dir > 0) return STEPS.find((s) => s > current + 0.001) ?? STEPS[STEPS.length - 1]
  return [...STEPS].reverse().find((s) => s < current - 0.001) ?? STEPS[0]
}

/** One page's canvas, mounted only while it is near the viewport. */
function PageCanvas({
  session,
  page,
  zoom
}: {
  session: Session
  page: BinderPage
  zoom: number
}): React.JSX.Element {
  const canvas = useRef<HTMLCanvasElement>(null)
  // The error belongs to this page. It used to be lifted into one shared
  // slot that replaced the whole column: one unreadable page blanked every
  // other page, and with no canvas left mounted nothing could ever clear it.
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const src = sourceOf(session, page)
    if (!src || !canvas.current) return
    let live = true
    renderInto(
      canvas.current,
      src.id,
      src.path,
      page.index,
      page.rotate,
      { mode: 'scale', factor: zoom },
      src.kind,
      page.crop
    )
      .then(() => live && setError(null))
      .catch((e) => live && setError(plainError(e, 'This page could not be drawn.')))
    return () => {
      live = false
    }
  }, [page.id, page.rotate, page.crop, zoom, session.sources])

  return (
    <>
      <canvas ref={canvas} className="sheet" />
      {error && (
        <div className="error sheet-error" role="alert">
          Could not render this page: {error}
        </div>
      )}
    </>
  )
}

export function PageView({
  pageMoveAction,
  session,
  documentId,
  sourceHighlight,
  sourceJumpSeq,
  findHighlight,
  findJumpSeq,
  commentHighlight,
  commentJumpSeq,
  backToTapeSeq,
  markReveal,
  page,
  pageIndex,
  pageCount,
  onGoto,
  onCurrentPage,
  armed,
  selectedMarkId,
  onPlaceMark,
  onSelectMark,
  onMoveMark,
  activeTapeId,
  onActivateTape,
  tapeBuffer,
  tapeOp,
  onTapeKey,
  onBeginMoveTape,
  onMoveTape,
  onEndMoveTape,
  onBeginTitleTape,
  onTitleTape,
  onEndTitleTape,
  onDeleteTape,
  onJumpTapeSource,
  shapeColor,
  selectedShapeId,
  onDrawShape,
  onFollowLink,
  onSelectShape,
  onMoveShape,
  onResizeShape,
  onTextShape
}: {
  session: Session
  documentId: string
  sourceHighlight: TapeSource | null
  sourceJumpSeq: number
  findHighlight: BinderFindHit | null
  findJumpSeq: number
  /** A native PDF comment chosen in the Comments panel; shown only on its own binder page. */
  commentHighlight: BinderComment | null
  commentJumpSeq: number
  backToTapeSeq: number
  markReveal: { location: MarkLocation; seq: number } | null
  page: BinderPage | null
  pageIndex: number
  pageCount: number
  pageMoveAction?: React.ReactNode
  onGoto: (index: number) => void
  /** Reports the page the reader is actually looking at, as they scroll. */
  /** Reports the page scrolled to; false when the report is not taken up. */
  onCurrentPage: (id: string) => boolean
  armed: { kind: ToolKind; text?: string } | null
  selectedMarkId: string | null
  onPlaceMark: (pageId: string, nx: number, ny: number) => void
  onSelectMark: (id: string | null) => void
  onMoveMark: (id: string, nx: number, ny: number) => void
  activeTapeId: string | null
  onActivateTape: (id: string | null) => void
  tapeBuffer: string
  tapeOp: TapeOp
  onTapeKey: (key: string) => void
  onBeginMoveTape: (id: string) => symbol
  onMoveTape: (gesture: symbol, nx: number, ny: number) => void
  onEndMoveTape: (gesture: symbol, cancel: boolean) => void
  onBeginTitleTape: (id: string) => void
  onTitleTape: (id: string, title: string) => void
  onEndTitleTape: (id: string) => void
  onDeleteTape: (id: string) => void
  onJumpTapeSource: (source: TapeSource, origin?: TapeEvidenceOrigin) => void
  shapeColor: string
  selectedShapeId: string | null
  onDrawShape: (pageId: string, nx: number, ny: number, nx2: number, ny2: number) => void
  /** A link in a source page was clicked; the caller maps it to a binder page. */
  onFollowLink: (sourceId: string, toIndex: number) => void
  onSelectShape: (id: string | null) => void
  onMoveShape: (id: string, dx: number, dy: number) => void
  onResizeShape: (id: string, patch: Partial<Shape>) => void
  onTextShape: (id: string, text: string) => void
}): React.JSX.Element {
  const holder = useRef<HTMLDivElement>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const [box, setBox] = useState({ w: 800, h: 900 })
  const [zoom, setZoom] = useState<Zoom>({ mode: 'fitWidth' })
  /** Two pages side by side (1-2, 3-4, ...), like a printed spread. */
  const [spread, setSpread] = useState(false)
  const [scrollTop, setScrollTop] = useState(0)
  const [rulerVisible, setRulerVisible] = useState(false)
  const [rulerPin, setRulerPin] = useState<RulerPin | null>(null)
  const [rulerNotice, setRulerNotice] = useState('')
  const [pinGoSeq, setPinGoSeq] = useState(0)
  const pendingPinnedGo = useRef<string | null>(null)
  const pinnedGoTimer = useRef(0)
  /** Where a programmatic scroll is headed, so arrival can be detected. */
  const programmaticTarget = useRef<number | null>(null)
  /** Set while WE scroll, so the scroll handler doesn't fight the jump. */
  const programmatic = useRef(false)
  /** The page of the same spread row that sideways scrolling just selected, until the layout effect sees it. */
  const pannedTo = useRef<string | null>(null)
  /** The one pending arrival fallback, so a stale one cannot clear a live jump. */
  const settleTimer = useRef(0)
  const consumedMarkReveal = useRef<number | null>(null)
  const consumedSourceJump = useRef<number | null>(null)
  const consumedFindJump = useRef<{ seq: number; geometry: string } | null>(null)
  const consumedCommentJump = useRef<{ seq: number; geometry: string } | null>(null)
  const consumedBackToTape = useRef(backToTapeSeq)

  const pages = session.pages
  const activePin = rulerPin?.documentId === documentId &&
    pages.some((item) => item.id === rulerPin.pageId) ? rulerPin : null

  useEffect(() => {
    setRulerPin(null)
    setRulerNotice('')
    pendingPinnedGo.current = null
    if (pinnedGoTimer.current) window.clearTimeout(pinnedGoTimer.current)
  }, [documentId])
  useEffect(() => {
    if (rulerPin?.documentId === documentId && !pages.some((item) => item.id === rulerPin.pageId)) {
      setRulerPin(null)
      setRulerNotice('Pinned page was removed from this binder.')
      pendingPinnedGo.current = null
      if (pinnedGoTimer.current) window.clearTimeout(pinnedGoTimer.current)
    }
  }, [rulerPin, pages, documentId])

  useEffect(() => {
    const el = holder.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => {
      // The column's own width, without the vertical scroll bar. Windows draws
      // that bar beside the page, so fitting to the holder made every page 15
      // or so pixels too wide and left a sideways scroll bar under Fit W.
      const inner = scroller.current?.clientWidth ?? entry.contentRect.width
      setBox({
        w: Math.max(200, Math.floor(inner - PAD)),
        h: Math.max(200, Math.floor(entry.contentRect.height - PAD))
      })
    })
    ro.observe(el)
    return () => ro.disconnect()
    // The scroller exists only once there is a page to show.
  }, [pages.length > 0])

  // Fit measures the CURRENT page. Mixed page sizes are normal in a binder, and
  // fitting to the widest would shrink every other page to suit one outlier.
  const fitRef = page ?? pages[0] ?? null
  const fitSize = fitRef ? pageSize(fitRef) : { w: 612, h: 792 }
  const across = spread && pages.length > 1 ? 2 : 1
  const fitW = Math.max(1, box.w - (across - 1) * GAP) / (fitSize.w * across)
  const effective =
    zoom.mode === 'scale'
      ? zoom.factor
      : zoom.mode === 'fitWidth'
        ? fitW
        : Math.min(fitW, box.h / fitSize.h)

  // Fitting measures one page, and a neighbour is often a pixel or two wider.
  // Let it use the margin beside the column before a sideways bar appears.
  const fitSlack = across === 1 && zoom.mode !== 'scale' ? PAD - 8 : 0

  /** Slot offsets, so a page can be scrolled to without measuring the DOM. */
  let y = 0
  const tops: number[] = []
  const heights: number[] = []
  /** Horizontal offset from the column centre in a spread; null when centred. */
  const lefts: (number | null)[] = []
  if (across === 2) {
    for (let i = 0; i < pages.length; i += 2) {
      const a = pageSize(pages[i])
      const b = i + 1 < pages.length ? pageSize(pages[i + 1]) : null
      const ha = Math.ceil(a.h * effective)
      const hb = b ? Math.ceil(b.h * effective) : 0
      tops.push(y)
      heights.push(ha)
      if (b) {
        lefts.push(-Math.ceil(a.w * effective) - GAP / 2)
        tops.push(y)
        heights.push(hb)
        lefts.push(GAP / 2)
      } else {
        lefts.push(null)
      }
      y += Math.max(ha, hb) + GAP
    }
  } else {
    for (const p of pages) {
      const s = pageSize(p)
      const h = Math.ceil(s.h * effective)
      tops.push(y)
      heights.push(h)
      lefts.push(null)
      y += h + GAP
    }
  }
  const totalHeight = Math.max(0, y - GAP)
  /**
   * `tops` is rebuilt every render, so its IDENTITY always changes and any
   * effect depending on it re-runs every render — which is not what "when the
   * geometry changes" means. The scroll effect below stacked a fresh 1200ms
   * fallback timer per render, and a timer armed by an earlier render fired
   * while a later jump was still travelling, cleared `programmatic`, and let
   * the scroll handler overwrite the page. Depend on the VALUE.
   */
  const topsKey = tops.join(',')

  const viewH = box.h + PAD
  const lo = scrollTop - viewH * OVERSCAN
  const hi = scrollTop + viewH * (1 + OVERSCAN)

  /** The page the reader is looking at: the last one starting above the fold. */
  const seenTop = useRef(0)
  const onScroll = useCallback(() => {
    const el = scroller.current
    if (!el) return
    const sideways = el.scrollTop === seenTop.current
    seenTop.current = el.scrollTop
    setScrollTop(el.scrollTop)
    setRulerNotice((current) => current.startsWith('The ruler is between pages') ? '' : current)
    // A programmatic jump is over when the column has ARRIVED, not when a timer
    // says so. This used to clear after a flat 60ms, and a long jump — page 1 to
    // page 11 — does not always settle inside it: a late scroll event then ran
    // the handler below, recomputed the page from scroll position, and set
    // currentId back to where the reader had been. Intermittent by construction,
    // and it hit whichever navigation happened to be slowest.
    if (programmatic.current) {
      const target = programmaticTarget.current
      if (target === null || Math.abs(el.scrollTop - target) <= 2) {
        programmatic.current = false
        programmaticTarget.current = null
      }
      return
    }
    // Moving sideways in a single column does not change which page is being read.
    if (sideways && across === 1) return
    // A third down the viewport, not the very top: at a page boundary the page
    // filling most of the screen is the one you are reading, and a fixed 80px
    // offset kept naming the page that was mostly scrolled past.
    const probe = el.scrollTop + (el.clientHeight || 1) * 0.35
    let idx = 0
    for (let i = 0; i < tops.length; i++) {
      if (tops[i] <= probe) idx = i
      else break
    }
    // A spread row's two pages share one top; choose by how much of each is
    // visible across the viewport, so horizontal scrolling counts too.
    if (across === 2 && idx > 0 && tops[idx - 1] === tops[idx]) {
      const view = el.getBoundingClientRect()
      const width = (i: number): number => {
        const slot = el.querySelector<HTMLElement>(`.page-slot[data-page-id="${CSS.escape(pages[i]?.id ?? '')}"]`)
        if (!slot) return 0
        const r = slot.getBoundingClientRect()
        return Math.max(0, Math.min(r.right, view.right) - Math.max(r.left, view.left))
      }
      const current = page?.id === pages[idx - 1]?.id ? 'left' : page?.id === pages[idx]?.id ? 'right' : null
      if (pickSpreadPage([width(idx - 1), width(idx)], current) === 'left') idx -= 1
    }
    const id = pages[idx]?.id
    if (id && id !== page?.id) {
      const accepted = onCurrentPage(id)
      pannedTo.current = accepted && across === 2 && tops[idx] === tops[pageIndex] ? id : null
    }
  }, [tops, pages, page?.id, pageIndex, onCurrentPage, across])

  /**
   * Fit measures the current page, so a wider neighbour (a landscape sheet, or
   * the whole page beside a cropped one) overflows the column. Every page is
   * centred in it, so centring the column keeps the fitted page wholly in view.
   */
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el || across !== 1 || zoom.mode === 'scale') return
    // Measured from the column, not from scrollWidth: a page still showing its
    // last drawing at the old zoom sticks out of its slot for a moment and made
    // this overshoot, which cut off the left edge of the page after Find opened.
    const column = el.querySelector<HTMLElement>('.sheet-column')
    if (column) el.scrollLeft = Math.round((column.offsetWidth + PAD - el.clientWidth) / 2)
  }, [pageIndex, topsKey, across, zoom.mode, box.w])

  /** Bring a page into view when NAVIGATION changed it, not scrolling. */
  // Depends on `tops`, not on pageIndex alone. The geometry is recomputed
  // whenever the page list or zoom changes — including when a live agent pushes
  // a session — and if pageIndex changed BEFORE the new geometry existed, this
  // effect read `undefined`, returned having scrolled nothing, and never ran
  // again. The column stayed at the top while currentId said page 6, and the
  // next scroll event duly "corrected" currentId back to page 1. That is what
  // made following an agent look intermittent: it was not the follow failing,
  // it was the scroll never happening and the page tracker overwriting it.
  useLayoutEffect(() => {
    // Panning sideways across a zoomed spread names the other page of the same
    // row. That is not navigation: going to the page's top would lose the place.
    const panned = pannedTo.current !== null && pannedTo.current === page?.id
    pannedTo.current = null
    if (sourceHighlight || findHighlight || commentHighlight) {
      pendingPinnedGo.current = null
      return
    }
    if (panned) return
    if (pendingPinnedGo.current === page?.id) return
    // An intervening page command supersedes a pending ruler return.
    if (pendingPinnedGo.current) pendingPinnedGo.current = null
    const el = scroller.current
    const top = tops[pageIndex]
    if (!el || top === undefined) return
    // Already comfortably in view? Leave the reader where they are, or every
    // scroll would yank the column back to the page boundary.
    if (top >= el.scrollTop - 4 && top < el.scrollTop + viewH * 0.6) return
    programmatic.current = true
    programmaticTarget.current = top
    el.scrollTo({ top, behavior: 'auto' })
    // Fallback only. If the column was already at `top`, no scroll event fires
    // and the arrival check above never runs — without this, programmatic would
    // stay true and the reader's own scrolling would stop updating the page.
    // Replace any pending fallback rather than adding one: an older timer
    // clearing the flag mid-jump is precisely the bug `topsKey` also fixes.
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
    // `topsKey` rather than `tops` on purpose — it is the same geometry by
    // value, and the array's identity changes every render. Keep it that way if
    // a dependency linter is ever added here.
  }, [pageIndex, topsKey, sourceHighlight, findHighlight, commentHighlight])

  /** Figure jumps target the ink in both axes, including on rotated pages. */
  useLayoutEffect(() => {
    if (!sourceHighlight) return
    const el = scroller.current
    if (!el || page?.id !== sourceHighlight.page || consumedSourceJump.current === sourceJumpSeq) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === sourceHighlight.page)
    if (!slot) return
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width,
      nx: (sourceHighlight.rect[0] + sourceHighlight.rect[2]) / 2,
      ny: (sourceHighlight.rect[1] + sourceHighlight.rect[3]) / 2,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    consumedSourceJump.current = sourceJumpSeq
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top)
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
    requestAnimationFrame(() => el.querySelector<HTMLElement>('[data-source-highlight="true"]')?.focus({ preventScroll: true }))
  }, [sourceHighlight, sourceJumpSeq, page?.id, topsKey])

  /** Find marks are transient and get their own two-axis landing request. */
  const findGeometryKey = `${topsKey}:${box.w}:${box.h}:${effective}`
  useLayoutEffect(() => {
    if (!findHighlight) return
    const el = scroller.current
    if (!el || page?.id !== findHighlight.pageId ||
      (consumedFindJump.current?.seq === findJumpSeq && consumedFindJump.current.geometry === findGeometryKey)) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === findHighlight.pageId)
    if (!slot) return
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width,
      nx: (findHighlight.rect[0] + findHighlight.rect[2]) / 2,
      ny: (findHighlight.rect[1] + findHighlight.rect[3]) / 2,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    consumedFindJump.current = { seq: findJumpSeq, geometry: findGeometryKey }
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top)
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
  }, [findHighlight, findJumpSeq, page?.id, findGeometryKey])

  /** A native PDF comment lands the same way, at whatever zoom, from the measured page slot. */
  useLayoutEffect(() => {
    if (!commentHighlight) return
    const el = scroller.current
    if (!el || page?.id !== commentHighlight.pageId ||
      (consumedCommentJump.current?.seq === commentJumpSeq && consumedCommentJump.current.geometry === findGeometryKey)) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === commentHighlight.pageId)
    if (!slot) return
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width,
      nx: (commentHighlight.rect[0] + commentHighlight.rect[2]) / 2,
      ny: (commentHighlight.rect[1] + commentHighlight.rect[3]) / 2,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    consumedCommentJump.current = { seq: commentJumpSeq, geometry: findGeometryKey }
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top)
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
  }, [commentHighlight, commentJumpSeq, page?.id, findGeometryKey])

  /** Only the explicit Back command restores tape context. Other clears leave the viewport alone. */
  useLayoutEffect(() => {
    if (sourceHighlight || consumedBackToTape.current === backToTapeSeq) return
    const tape = (session.tapes ?? []).find((item) => item.id === activeTapeId)
    const el = scroller.current
    if (!tape || !el || page?.id !== tape.page) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === tape.page)
    if (!slot) return
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width, nx: tape.nx, ny: tape.ny,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    consumedBackToTape.current = backToTapeSeq
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top)
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
  }, [sourceHighlight, activeTapeId, page?.id, backToTapeSeq, topsKey])

  /** Land once from the measured page slot; its canvas and marks may still be virtual. */
  useLayoutEffect(() => {
    const location = markReveal?.location
    const seq = markReveal?.seq
    const el = scroller.current
    if (!location || seq === undefined || !el || selectedMarkId !== location.id ||
      page?.id !== location.pageId || consumedMarkReveal.current === seq) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === location.pageId)
    if (!slot) return // every slot is laid out; never guess an offscreen page origin
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width,
      nx: location.nx, ny: location.ny,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    consumedMarkReveal.current = seq
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top) // materialize a distant virtual page on the next render
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
  }, [markReveal?.seq, selectedMarkId, page?.id, topsKey])

  /** Return to the pinned physical line even when its page canvas is virtual. */
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el || !activePin || pendingPinnedGo.current !== activePin.pageId || page?.id !== activePin.pageId) return
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot'))
      .find((item) => item.dataset.pageId === activePin.pageId)
    if (!slot) return
    const slotRect = slot.getBoundingClientRect()
    const scrollerRect = el.getBoundingClientRect()
    const line = displayedPin(activePin, page)
    const target = markRevealTarget({
      pageTop: el.scrollTop + slotRect.top - scrollerRect.top,
      pageHeight: slotRect.height,
      pageLeft: el.scrollLeft + slotRect.left - scrollerRect.left,
      pageWidth: slotRect.width,
      nx: line.axis === 'x' ? Math.min(1, Math.max(0, line.fraction)) : 0.5,
      ny: line.axis === 'y' ? Math.min(1, Math.max(0, line.fraction)) : 0.5,
      viewportWidth: el.clientWidth, viewportHeight: el.clientHeight,
      contentWidth: el.scrollWidth, contentHeight: el.scrollHeight
    })
    pendingPinnedGo.current = null
    if (pinnedGoTimer.current) window.clearTimeout(pinnedGoTimer.current)
    programmatic.current = true
    programmaticTarget.current = target.top
    el.scrollTo({ ...target, behavior: 'auto' })
    setScrollTop(target.top)
    if (settleTimer.current) window.clearTimeout(settleTimer.current)
    settleTimer.current = window.setTimeout(() => {
      programmatic.current = false
      programmaticTarget.current = null
      settleTimer.current = 0
    }, 1200)
  }, [activePin, pinGoSeq, page?.id, topsKey])

  const nudgeZoom = useCallback(
    (dir: 1 | -1) => setZoom({ mode: 'scale', factor: stepFrom(effective, dir) }),
    [effective]
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (!(e.metaKey || e.ctrlKey)) return
      if (e.key === '=' || e.key === '+') {
        e.preventDefault()
        nudgeZoom(1)
      } else if (e.key === '-' || e.key === '_') {
        e.preventDefault()
        nudgeZoom(-1)
      } else if (e.key === '0') {
        e.preventDefault()
        setZoom({ mode: 'fitWidth' })
      } else if (e.key === '9') {
        e.preventDefault()
        setZoom({ mode: 'fitPage' })
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [nudgeZoom])

  /** ⌘/Ctrl + wheel zooms; a plain wheel scrolls the binder, as it should. */
  const onWheel = useCallback(
    (e: React.WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return
      e.preventDefault()
      setZoom({
        mode: 'scale',
        factor: Math.min(8, Math.max(0.1, effective * (e.deltaY < 0 ? 1.1 : 1 / 1.1)))
      })
    },
    [effective]
  )

  const logicalLabel = page ? formatBinderPageLabel(session, pageIndex) : ''
  const showLabel = !!logicalLabel && logicalLabel !== String(pageIndex + 1)
  const pinRow = (clientY: number): void => {
    const el = scroller.current
    if (!el) return
    const viewport = el.getBoundingClientRect()
    const slot = Array.from(el.querySelectorAll<HTMLElement>('.page-slot')).find((item) => {
      const rect = item.getBoundingClientRect()
      return rect.top <= clientY && clientY <= rect.bottom &&
        rect.right > viewport.left && rect.left < viewport.right
    })
    const physicalPage = pages.find((item) => item.id === slot?.dataset.pageId)
    if (!slot || !physicalPage) {
      setRulerNotice('The ruler is between pages. Move it onto a displayed page to pin.')
      return
    }
    const rect = slot.getBoundingClientRect()
    const rendered = slot.querySelector<HTMLCanvasElement>('canvas.sheet')
    const canvasRect = rendered?.getBoundingClientRect()
    if (!rendered?.style.width || !canvasRect ||
        Math.abs(canvasRect.width - rect.width) > 2 || Math.abs(canvasRect.height - rect.height) > 2) {
      setRulerNotice('This page is still rendering. Try pinning after it appears.')
      return
    }
    const [, fraction] = pageToTurned(0, Math.min(1, Math.max(0, (clientY - rect.top) / rect.height)), physicalPage)
    const rotation = quarterTurn(physicalPage.rotate)
    setRulerPin({ documentId, pageId: physicalPage.id,
      axis: rotation === 90 || rotation === 270 ? 'x' : 'y',
      fraction: rotation === 180 || rotation === 270 ? 1 - fraction : fraction,
      rotationAtPin: rotation })
    setRulerNotice('')
  }
  const goToPin = (): void => {
    if (!activePin) return
    const index = pages.findIndex((item) => item.id === activePin.pageId)
    if (index < 0) return
    pendingPinnedGo.current = activePin.pageId
    setPinGoSeq((current) => current + 1)
    onGoto(index)
    if (pinnedGoTimer.current) window.clearTimeout(pinnedGoTimer.current)
    pinnedGoTimer.current = window.setTimeout(() => {
      pendingPinnedGo.current = null
      pinnedGoTimer.current = 0
    }, 1200)
    setRulerNotice('')
  }
  return (
    <div className="pageview" ref={holder} onWheel={onWheel}>
      {pages.length > 0 ? (
        <>
          <div className="pageview-bar">
            <span className="pagenav">
              <button
                onClick={() => onGoto(pageIndex - 1)}
                disabled={pageIndex <= 0}
                title="Previous page  ↑"
              >
                ‹
              </button>
              <input
                className="pagenum"
                value={pageIndex + 1}
                onChange={(e) => {
                  const n = parseInt(e.target.value.replace(/\D/g, ''), 10)
                  if (!Number.isNaN(n)) onGoto(n - 1)
                }}
                title="Jump to binder page"
                aria-label="Physical binder page"
              />
              <span className="pagetotal">/ {pageCount}</span>
              <button
                onClick={() => onGoto(pageIndex + 1)}
                disabled={pageIndex >= pageCount - 1}
                title="Next page  ↓"
              >
                ›
              </button>
            </span>
            {pageMoveAction}
            <span className="pageview-caption" title={page ? pageProvenance(session, page) : ''}>
              {showLabel && <span className="page-logical-label" title={logicalLabel}>Label {logicalLabel} · </span>}
              {page ? pageProvenance(session, page) : ''}
              {page && page.rotate !== 0 && <span className="tag">rotated {page.rotate}°</span>}
              {page?.crop && <span className="tag">cropped</span>}
            </span>
            <span className="zoom">
              <button type="button" className="ruler-toggle" aria-label="Reading ruler"
                aria-pressed={rulerVisible} onClick={() => setRulerVisible(!rulerVisible)}>
                Ruler
              </button>
              <button onClick={() => nudgeZoom(-1)} title={`Zoom out  ${MOD}−`}>
                −
              </button>
              <span className="zoom-pct" title="Current zoom">
                {Math.round(effective * 100)}%
              </span>
              <button onClick={() => nudgeZoom(1)} title={`Zoom in  ${MOD}+`}>
                +
              </button>
              <button
                className={zoom.mode === 'fitWidth' ? 'on' : ''}
                onClick={() => setZoom({ mode: 'fitWidth' })}
                title={`Fit width  ${MOD}0`}
              >
                Fit W
              </button>
              <button
                className={zoom.mode === 'fitPage' ? 'on' : ''}
                onClick={() => setZoom({ mode: 'fitPage' })}
                title={`Fit page  ${MOD}9`}
              >
                Fit P
              </button>
              <button
                className={`two-page-toggle${spread ? ' on' : ''}`}
                aria-pressed={spread}
                onClick={() => setSpread((on) => !on)}
                title="Two pages side by side"
              >
                2-up
              </button>
              <button
                className={zoom.mode === 'scale' && Math.abs(zoom.factor - 1) < 0.01 ? 'on' : ''}
                onClick={() => setZoom({ mode: 'scale', factor: 1 })}
                title="Actual size"
              >
                100%
              </button>
            </span>
          </div>

          <ReadingRuler visible={rulerVisible} scroller={scroller}
            pinned={!!activePin}
            pinDescription={activePin ? (() => {
              const index = pages.findIndex((item) => item.id === activePin.pageId)
              const label = formatBinderPageLabel(session, index)
              return `Pinned to binder page ${index + 1}${label && label !== String(index + 1) ? ` (label ${label})` : ''}.`
            })() : ''}
            onPin={pinRow} onGo={goToPin}
            onUnpin={() => {
              pendingPinnedGo.current = null
              if (pinnedGoTimer.current) window.clearTimeout(pinnedGoTimer.current)
              setRulerPin(null)
              setRulerNotice('Pinned row cleared.')
            }}
            onMove={() => setRulerNotice('')}
            notice={rulerNotice} />
          <div className="sheet-scroll" ref={scroller} onScroll={onScroll}>
            <div className="sheet-column" style={{ height: totalHeight,
              minWidth: across * Math.max(0, ...pages.map((item) => Math.ceil(pageSize(item).w * effective))) +
                (across - 1) * GAP - fitSlack }}>
                {pages.map((p, i) => {
                  const top = tops[i]
                  const h = heights[i]
                  const near = top + h >= lo && top <= hi
                  const w = Math.ceil(pageSize(p).w * effective)
                  return (
                    <div
                      key={p.id}
                      className={`page-slot${page?.id === p.id ? ' is-current' : ''}`}
                      data-page-id={p.id}
                      style={lefts[i] === null ? { top, height: h, width: w }
                        : { top, height: h, width: w, left: `calc(50% + ${lefts[i]}px)`, transform: 'none' }}
                    >
                      {near ? (
                        <div className="sheet-stack">
                          <PageCanvas session={session} page={p} zoom={effective} />
                          <MarkLayer
                            marks={marksOnPage(session, p.id)}
                            graphicAssets={session.graphicAssets ?? {}}
                            width={w}
                            height={h}
                            scale={effective}
                            armed={armed}
                            selectedId={selectedMarkId}
                            onPlace={(nx, ny) => onPlaceMark(p.id, nx, ny)}
                            onSelect={onSelectMark}
                            onMove={onMoveMark}
                          />
                          <ShapeLayer
                            shapes={shapesOnPage(session, p.id)}
                            width={w}
                            height={h}
                            scale={effective}
                            armed={armed}
                            color={shapeColor}
                            selectedId={selectedShapeId}
                            onDraw={(a, b, c, d) => onDrawShape(p.id, a, b, c, d)}
                            onSelect={onSelectShape}
                            onMove={onMoveShape}
                            onResize={onResizeShape}
                            onText={onTextShape}
                          />
                          <LinkLayer
                            session={session}
                            page={p}
                            width={w}
                            height={h}
                            armed={!!armed}
                            onFollow={onFollowLink}
                          />
                          <TapeLayer
                            tapes={tapesOnPage(session, p.id)}
                            width={w}
                            height={h}
                            scale={effective}
                            activeId={activeTapeId}
                            armed={armed}
                            buffer={tapeBuffer}
                            pendingOp={tapeOp}
                            onActivate={onActivateTape}
                            onKey={onTapeKey}
                            onBeginMove={onBeginMoveTape}
                            onMove={onMoveTape}
                            onEndMove={onEndMoveTape}
                            onBeginTitle={onBeginTitleTape}
                            onTitle={onTitleTape}
                            onEndTitle={onEndTitleTape}
                            onDelete={onDeleteTape}
                            onJumpSource={onJumpTapeSource}
                          />
                          {sourceHighlight?.page === p.id && (
                            <div className="source-highlight" data-source-highlight="true"
                              data-source-label={sourceHighlight.context || `Printed figure ${sourceHighlight.text}`} tabIndex={-1}
                              role="note" aria-label={`Printed figure ${sourceHighlight.text}`}
                              style={{ left: `${sourceHighlight.rect[0] * 100}%`, top: `${sourceHighlight.rect[1] * 100}%`,
                                width: `${(sourceHighlight.rect[2] - sourceHighlight.rect[0]) * 100}%`,
                                height: `${(sourceHighlight.rect[3] - sourceHighlight.rect[1]) * 100}%` }} />
                          )}
                          {findHighlight?.pageId === p.id && (
                            <div className="binder-find-highlight" data-find-highlight="true"
                              data-find-label={findHighlight.row || findHighlight.text} tabIndex={-1}
                              role="note" aria-label={`Find result: ${findHighlight.row || findHighlight.text}`}
                              style={{ left: `${findHighlight.rect[0] * 100}%`, top: `${findHighlight.rect[1] * 100}%`,
                                width: `${(findHighlight.rect[2] - findHighlight.rect[0]) * 100}%`,
                                height: `${(findHighlight.rect[3] - findHighlight.rect[1]) * 100}%` }} />
                          )}
                          {commentHighlight?.pageId === p.id && (() => {
                            const [left, top, right, bottom] = commentHighlight.rect
                            const label = `Comment location: ${commentHighlight.kind === 'Text' ? 'note' : 'highlight'} on page ${commentHighlight.binderPage}`
                            return <>
                              {(commentHighlight.quads ?? []).map((quad, at) => {
                                const xs = [quad[0], quad[2], quad[4], quad[6]]
                                const ys = [quad[1], quad[3], quad[5], quad[7]]
                                return <div key={at} className="source-comment-quad" data-comment-quad={at} aria-hidden="true"
                                  style={{ left: `${Math.min(...xs) * 100}%`, top: `${Math.min(...ys) * 100}%`,
                                    width: `${(Math.max(...xs) - Math.min(...xs)) * 100}%`,
                                    height: `${(Math.max(...ys) - Math.min(...ys)) * 100}%` }} />
                              })}
                              <div className="source-comment-highlight" data-comment-highlight="true"
                                data-comment-id={commentHighlight.id} data-comment-kind={commentHighlight.kind}
                                tabIndex={-1} role="note" aria-label={label}
                                style={{ left: `${left * 100}%`, top: `${top * 100}%`,
                                  width: `${(right - left) * 100}%`, height: `${(bottom - top) * 100}%` }} />
                              {/* A fixed-size ring keeps a 24-point note findable at 25% zoom. */}
                              <div className="source-comment-ring" data-comment-ring="true" aria-hidden="true"
                                style={{ left: `${(left + right) * 50}%`, top: `${(top + bottom) * 50}%` }} />
                            </>
                          })()}
                        </div>
                      ) : (
                        // A placeholder holds the slot's height, so scrolling
                        // past unrendered pages never reflows the column.
                        <div className="sheet sheet-pending" style={{ width: w, height: h }} />
                      )}
                      {rulerVisible && activePin?.pageId === p.id && (() => {
                        const line = displayedPin(activePin, p)
                        if (line.fraction < 0 || line.fraction > 1) return null
                        return <div className={`pinned-reading-guide ${line.axis === 'x' ? 'is-vertical' : 'is-horizontal'}`}
                          data-page-id={p.id} data-axis={line.axis} data-physical-axis={activePin.axis}
                          data-physical-fraction={activePin.fraction.toFixed(6)}
                          data-pinned-rotation={activePin.rotationAtPin}
                          style={line.axis === 'x' ? { left: `${line.fraction * 100}%` } : { top: `${line.fraction * 100}%` }}
                          aria-hidden="true" />
                      })()}
                      <span className="page-slot-num">{i + 1}</span>
                    </div>
                  )
                })}
            </div>
          </div>
        </>
      ) : (
        <div className="pageview-empty">No page selected</div>
      )}
    </div>
  )
}
