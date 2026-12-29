import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { marginsFromCrop, type CropMargins } from '../../../shared/page-crop'
import {
  draftFromMargins, dragFrame, drawFrame, EDGES, isZero, readDraft, type FrameHandle, type MarginDraft
} from '../crop-frame'
import { dialogKeyHandler } from '../dialog-focus'
import { renderInto } from '../pdf'
import { cropPages, cropsFromMargins, sourceOf, type PageCropChange, type Session } from '../session'

const HANDLES: FrameHandle[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']
const STAGE_W = 520
const STAGE_H = 460

type Drag =
  | { kind: 'adjust'; handle: FrameHandle; x: number; y: number; from: CropMargins }
  | { kind: 'draw'; x: number; y: number }

/**
 * Crop pages of the open binder.
 *
 * The frame and the four margin fields are one set of numbers: points hidden on
 * each side of the whole page as it is seen now. The crop is one undo step in
 * the binder. The PDF it came from is never changed.
 */
export function CropPagesWorkspace({ session, ids, currentId, onApply, onSaveCopy, onClose }: {
  session: Session
  /** The pages to crop, in binder order. */
  ids: string[]
  currentId: string | null
  onApply: (next: Session, note: string) => void
  /** Leaves the binder alone and opens the separate cropped-copy tool instead. */
  onSaveCopy: () => void
  onClose: () => void
}): React.JSX.Element | null {
  // The choice of pages is made when the window opens. A page removed meanwhile drops out.
  const chosen = useRef(ids).current
  const targets = session.pages.filter((page) => chosen.includes(page.id))
  const shown = targets.find((page) => page.id === currentId) ?? targets[0]
  const source = { w: shown?.w ?? 612, h: shown?.h ?? 792 }
  const sideways = ((shown?.rotate ?? 0) / 90) % 2 !== 0
  const size = sideways ? { w: source.h, h: source.w } : source

  const dialog = useRef<HTMLFormElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const stage = useRef<HTMLDivElement>(null)
  const drag = useRef<Drag | null>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const [draft, setDraft] = useState<MarginDraft>(() => draftFromMargins(marginsFromCrop(shown?.crop, source, shown?.rotate)))
  const [error, setError] = useState('')
  const [drawError, setDrawError] = useState('')

  const read = readDraft(draft, size)
  const margins = 'margins' in read ? read.margins : null
  const lastGood = useRef<CropMargins>(margins ?? { left: 0, top: 0, right: 0, bottom: 0 })
  if (margins) lastGood.current = margins
  const frame = lastGood.current

  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    heading.current?.focus({ preventScroll: true })
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => root.querySelectorAll<HTMLElement>(selector),
        focus: (options) => root.focus(options)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (background) background.inert = false
      if (opener?.isConnected) opener.focus()
    }
  }, [])

  const file = shown ? sourceOf(session, shown) : undefined
  useEffect(() => {
    if (!shown || !file || !canvas.current) return
    let live = true
    setDrawError('')
    // The whole page, so the hidden part can be brought back.
    renderInto(canvas.current, file.id, file.path, shown.index, shown.rotate,
      { mode: 'fitPage', boxW: Math.min(STAGE_W, window.innerWidth - 80), boxH: Math.min(STAGE_H, Math.max(180, window.innerHeight - 420)) },
      file.kind)
      .catch((cause) => { if (live) setDrawError(String(cause?.message ?? cause)) })
    return () => { live = false }
  }, [shown?.id, shown?.index, shown?.rotate, file?.id, file?.path, file?.kind])

  // If every chosen page has left the binder there is nothing to crop.
  useEffect(() => { if (!shown) closeRef.current() }, [shown])

  const numbers = useMemo(
    () => targets.map((page) => session.pages.indexOf(page) + 1),
    [targets, session.pages]
  )
  if (!shown) return null
  const many = targets.length > 1
  const title = many ? `Crop ${targets.length} pages` : `Crop page ${numbers[0]}`
  const cropped = targets.filter((page) => page.crop)

  const change = (next: MarginDraft): void => { setDraft(next); setError('') }
  const at = (event: React.PointerEvent): { x: number; y: number } => {
    const box = stage.current!.getBoundingClientRect()
    return { x: ((event.clientX - box.left) / box.width) * size.w, y: ((event.clientY - box.top) / box.height) * size.h }
  }
  const press = (event: React.PointerEvent): void => {
    if (event.button !== 0 || !stage.current) return
    event.preventDefault()
    const { x, y } = at(event)
    const handle = (event.target as HTMLElement).dataset.handle as FrameHandle | undefined
    // With the whole page kept there is nothing to move, so a press draws a new frame.
    drag.current = handle && !(handle === 'move' && isZero(frame))
      ? { kind: 'adjust', handle, x, y, from: frame }
      : { kind: 'draw', x, y }
    stage.current.setPointerCapture(event.pointerId)
  }
  const move = (event: React.PointerEvent): void => {
    const held = drag.current
    if (!held) return
    const to = at(event)
    const next = held.kind === 'draw'
      ? drawFrame(held, to, size)
      : dragFrame(held.from, held.handle, to.x - held.x, to.y - held.y, size)
    if (next) change(draftFromMargins(next))
  }
  const release = (): void => { drag.current = null }

  const run = (changes: PageCropChange[], note: string): void => {
    const result = cropPages(session, changes)
    if ('error' in result) return setError(result.error)
    if (result.session === session) return setError('Nothing to change. The page already looks like this.')
    onApply(result.session, note)
    onClose()
  }
  const crop = (): void => {
    if (!margins) return
    const planned = cropsFromMargins(session, targets.map((page) => page.id), margins)
    if ('error' in planned) return setError(planned.error)
    run(planned.changes, `Cropped ${many ? `${targets.length} pages` : `page ${numbers[0]}`}.`)
  }

  const percent = (value: number, whole: number): string => `${(value / whole) * 100}%`
  const box = {
    left: percent(frame.left, size.w), top: percent(frame.top, size.h),
    right: percent(frame.right, size.w), bottom: percent(frame.bottom, size.h)
  }

  return createPortal(<div className="extract-pages-backdrop">
    <form ref={dialog} className="extract-pages-workspace crop-pages-workspace" role="dialog" aria-modal="true"
      aria-labelledby="crop-pages-title" tabIndex={-1} noValidate
      onSubmit={(event) => { event.preventDefault(); crop() }}>
      <header className="extract-pages-head">
        <h2 id="crop-pages-title" ref={heading} tabIndex={-1}>{title}</h2>
        <button type="button" onClick={onClose} aria-label="Close crop">Close</button>
      </header>
      <p>
        {many ? `Pages ${numbers.join(', ')}. The same margins are hidden on each one. Page ${session.pages.indexOf(shown) + 1} is shown.`
          : 'Drag the frame, or type how much to hide on each side.'}
      </p>
      <div className="crop-pages-stage" ref={stage} onPointerDown={press} onPointerMove={move}
        onPointerUp={release} onPointerCancel={release}>
        <canvas ref={canvas} aria-label={`Whole page ${session.pages.indexOf(shown) + 1}`} role="img" />
        <div className="crop-pages-frame" data-handle="move" style={box} aria-hidden="true">
          {HANDLES.map((handle) => <span key={handle} data-handle={handle} className={`crop-pages-handle is-${handle}`} />)}
        </div>
      </div>
      {drawError && <p className="extract-pages-error" role="alert">Could not draw this page: {drawError}</p>}
      <div className="extract-pages-crop-margins" role="group" aria-label="Points hidden on each side">
        {EDGES.map((edge) => <label key={edge}>{edge[0].toUpperCase() + edge.slice(1)} (pt)
          <input type="text" inputMode="decimal" aria-label={`Points hidden on the ${edge}`} value={draft[edge]}
            onChange={(event) => change({ ...draft, [edge]: event.target.value })} />
        </label>)}
      </div>
      {'error' in read
        ? <p className="extract-pages-input-error" role="status">{read.error}</p>
        : <p className="extract-pages-crop-identity" role="status">
            Shows {Math.round((size.w - frame.left - frame.right) * 10) / 10} × {Math.round((size.h - frame.top - frame.bottom) * 10) / 10} of {Math.round(size.w * 10) / 10} × {Math.round(size.h * 10) / 10} points. 72 points is one inch.
          </p>}
      {error && <p className="extract-pages-error" role="alert">{error}</p>}
      <p className="extract-pages-crop-warning">The hidden part stays in the file. Cropping is not redaction.</p>
      <div className="extract-pages-actions crop-pages-actions">
        <button type="button" className="crop-pages-copy" onClick={onSaveCopy}>Save a cropped copy instead…</button>
        <span className="spacer" />
        {cropped.length > 0 && <button type="button" onClick={() => run(
          cropped.map(({ id }) => ({ id })),
          `Removed the crop from ${cropped.length === 1 ? `page ${session.pages.indexOf(cropped[0]) + 1}` : `${cropped.length} pages`}.`
        )}>Remove crop</button>}
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="submit" className="extract-pages-primary" disabled={!margins}>Crop</button>
      </div>
      <footer>Undo brings the page back. Your original PDF is not changed.</footer>
    </form>
  </div>, document.body)
}
