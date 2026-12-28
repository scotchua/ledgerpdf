import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  SHAPE_COLORS,
  formatBinderPageLabel,
  marksByPage,
  statusOf,
  pageProvenance,
  sourceOf,
  type BinderPage,
  type Mark,
  type Session
} from '../session'
import { cropKey } from '../../../shared/page-crop'
import { renderThumb } from '../pdf'
import { MARK_COLOR } from './MarkLayer'
import { DELETE_KEY } from '../key-labels'
import { thumbnailContextTargetIds } from '../keyboard-shortcuts'
import { ROW_CHROME, THUMB_WIDTH, thumbnailAt, thumbnailGeometry, thumbnailOffsets, thumbnailWindow } from './thumbnail-window'

function Thumb({ session, page }: { session: Session; page: BinderPage }): React.JSX.Element {
  const src = sourceOf(session, page)
  const identity = src ? `${src.id}:${src.path}:${src.kind}:${src.fingerprint?.sha256 ?? ''}:${page.index}:${page.rotate}${cropKey(page.crop)}` : ''
  const [image, setImage] = useState<{ identity: string; url: string } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    if (!src) return
    renderThumb(src.id, src.path, page.index, page.rotate, THUMB_WIDTH, src.kind, controller.signal, page.crop)
      .then((url) => { if (!controller.signal.aborted) setImage({ identity, url }) })
      .catch(() => { if (!controller.signal.aborted) setImage(null) })
    return () => controller.abort()
  }, [identity])

  return image?.identity === identity ? (
    <img className="thumb-img" src={image.url} alt="" draggable={false} />
  ) : (
    <div className="thumb-img thumb-placeholder" />
  )
}

/**
 * Where the marks sit on this page, as colored dots.
 *
 * Deliberately dots and not the glyphs themselves: at rail scale a ✓ is
 * illegible and a lettered stamp is a smudge, and sizing either correctly would
 * need the page's point dimensions, which the rail doesn't have. The question
 * the rail answers is "which pages have I reviewed, and roughly where" — a dot
 * answers it honestly; a tiny glyph would only imply a precision it doesn't have.
 */
function MarkDots({ marks }: { marks: Mark[] }): React.JSX.Element {
  return (
    <div className="thumb-marks" aria-hidden="true">
      {marks.map((m) => (
        <span
          key={m.id}
          className="thumb-mark"
          style={{
            left: `${m.nx * 100}%`,
            top: `${m.ny * 100}%`,
            background: MARK_COLOR[m.kind]
          }}
        />
      ))}
    </div>
  )
}

interface Props {
  session: Session
  selected: Set<string>
  currentId: string | null
  onSelect: (id: string, mode: 'single' | 'toggle' | 'range') => void
  onReorder: (ids: string[], beforeIndex: number) => void
  onRotate?: (ids: string[], delta: number) => void
  onCrop?: (ids: string[]) => void
  onDelete?: (ids: string[]) => void
}

interface ContextMenuState {
  ids: string[]
  left: number
  top: number
  returnPageId: string
}

export function ThumbnailRail({
  session,
  selected,
  currentId,
  onSelect,
  onReorder,
  onRotate,
  onCrop,
  onDelete
}: Props): React.JSX.Element {
  const [dropAt, setDropAt] = useState<number | null>(null)
  const [dragPage, setDragPage] = useState<string | null>(null)
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null)
  const contextMenuRef = useRef<HTMLDivElement>(null)
  const dragY = useRef<number | null>(null)
  const gesture = useRef<{ pointer: number; page: string; ids: string[]; x: number; y: number; active: boolean } | null>(null)
  const [viewport, setViewport] = useState({ width: 155, height: 600, top: 0 })
  const railRef = useRef<HTMLDivElement>(null)
  const focusId = useRef<string | null>(null)
  const marks = useMemo(() => marksByPage(session), [session.marks])
  const offsets = useMemo(() => thumbnailOffsets(session.pages, viewport.width), [session.pages, viewport.width])
  const visible = thumbnailWindow(offsets, viewport.top, viewport.height)
  const mounted = Array.from({ length: visible.end - visible.start }, (_, n) => visible.start + n)
  const pinned = dragPage ? session.pages.findIndex(page => page.id === dragPage) : -1
  if (pinned >= 0 && pinned < visible.start) mounted.unshift(pinned)
  if (pinned >= visible.end && pinned >= 0) mounted.push(pinned)

  useLayoutEffect(() => {
    const rail = railRef.current
    if (!rail) return
    const measure = () => {
      const style = getComputedStyle(rail)
      const width = rail.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
      setViewport({ width, height: rail.clientHeight, top: rail.scrollTop })
    }
    const observer = new ResizeObserver(measure)
    observer.observe(rail)
    measure()
    return () => observer.disconnect()
  }, [])

  const clearDrag = useCallback(() => {
    const pointer = gesture.current?.pointer
    gesture.current = null
    dragY.current = null
    const rail = railRef.current
    if (pointer !== undefined && rail?.hasPointerCapture(pointer)) rail.releasePointerCapture(pointer)
    setDropAt(null)
    setDragPage(null)
  }, [])

  const closeContextMenu = useCallback((restoreFocus: boolean) => {
    setContextMenu((current) => {
      if (restoreFocus && current) {
        requestAnimationFrame(() => {
          const thumb = railRef.current?.querySelector<HTMLElement>(`[data-page-id="${current.returnPageId}"]`)
          ;(thumb ?? railRef.current)?.focus({ preventScroll: true })
        })
      }
      return null
    })
  }, [])

  useLayoutEffect(() => {
    clearDrag()
    setContextMenu(null)
  }, [session.pages, clearDrag])
  useEffect(() => {
    if (!contextMenu) return
    const first = contextMenuRef.current?.querySelector<HTMLElement>('[role="menuitem"]')
    first?.focus({ preventScroll: true })
    const away = (event: PointerEvent): void => {
      if (!contextMenuRef.current?.contains(event.target as Node)) setContextMenu(null)
    }
    const esc = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeContextMenu(true)
      }
    }
    const dismiss = (): void => setContextMenu(null)
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc, true)
    window.addEventListener('resize', dismiss)
    window.addEventListener('blur', dismiss)
    return () => {
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('keydown', esc, true)
      window.removeEventListener('resize', dismiss)
      window.removeEventListener('blur', dismiss)
    }
  }, [contextMenu, closeContextMenu])
  useEffect(() => {
    const clear = clearDrag
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') clear() }
    window.addEventListener('pointerup', clear)
    window.addEventListener('blur', clear)
    window.addEventListener('keydown', escape, true)
    return () => {
      window.removeEventListener('pointerup', clear)
      window.removeEventListener('blur', clear)
      window.removeEventListener('keydown', escape, true)
    }
  }, [clearDrag])

  useEffect(() => {
    const rail = railRef.current
    if (!rail || !dragPage) return
    let previous = performance.now()
    let frame = 0
    const scroll = (now: number): void => {
      const elapsed = Math.min(now - previous, 50) / 1000
      previous = now
      const y = dragY.current
      if (y !== null) {
        const bounds = rail.getBoundingClientRect()
        const edge = Math.min(56, bounds.height / 4)
        const depth = y < bounds.top + edge ? (y - bounds.top - edge) / edge :
          y > bounds.bottom - edge ? (y - bounds.bottom + edge) / edge : 0
        if (depth) rail.scrollTop += Math.sign(depth) * Math.min(1, depth * depth) * 6000 * elapsed
      }
      frame = requestAnimationFrame(scroll)
    }
    frame = requestAnimationFrame(scroll)
    return () => cancelAnimationFrame(frame)
  }, [dragPage])

  // Current page can be outside the mounted window. Scroll to its reserved
  // position without mounting intervening thumbnails.
  useLayoutEffect(() => {
    const rail = railRef.current
    if (!rail || !currentId) return
    const i = session.pages.findIndex((p) => p.id === currentId)
    if (i < 0) return
    const previous = rail.scrollTop
    const padding = parseFloat(getComputedStyle(rail).paddingTop)
    const top = offsets[i] + padding
    const bottom = offsets[i + 1] + padding - 8
    if (top < previous) rail.scrollTop = top
    else if (bottom > previous + rail.clientHeight) rail.scrollTop = bottom - rail.clientHeight
    if (previous !== rail.scrollTop) setViewport((v) => ({ ...v, top: rail.scrollTop }))
  }, [currentId, offsets])

  useEffect(() => {
    if (!focusId.current) return
    const card = Array.from(railRef.current?.querySelectorAll<HTMLElement>('.thumb') ?? [])
      .find((node) => node.dataset.pageId === focusId.current)
    if (card) {
      card.focus({ preventScroll: true })
      focusId.current = null
    }
  }, [currentId, visible.start, visible.end])

  const dragIds = (id: string): string[] =>
    selected.has(id) ? session.pages.filter((p) => selected.has(p.id)).map((p) => p.id) : [id]

  const insertionAt = (clientY: number): number => {
    const rail = railRef.current
    if (!rail) return 0
    const y = clientY - rail.getBoundingClientRect().top - parseFloat(getComputedStyle(rail).paddingTop) + rail.scrollTop
    if (y <= 0) return 0
    if (y >= offsets[offsets.length - 1]) return session.pages.length
    const i = thumbnailAt(offsets, y)
    return y < (offsets[i] + offsets[i + 1]) / 2 ? i : i + 1
  }

  const choose = (id: string, e: { shiftKey: boolean; metaKey: boolean; ctrlKey: boolean }) =>
    onSelect(id, e.shiftKey ? 'range' : e.metaKey || e.ctrlKey ? 'toggle' : 'single')

  const keyPage = (i: number, mode: 'single' | 'range') => {
    const p = session.pages[Math.max(0, Math.min(session.pages.length - 1, i))]
    if (!p) return
    focusId.current = p.id
    onSelect(p.id, mode)
  }

  return (
    <div
      className={dragPage ? 'rail rail-dragging' : 'rail'}
      ref={railRef}
      role="listbox"
      aria-label="Binder pages"
      aria-activedescendant={mounted.some(i => session.pages[i].id === currentId) ? `thumb-${currentId}` : undefined}
      aria-multiselectable="true"
      tabIndex={0}
      onScroll={(e) => {
        const rail = e.currentTarget
        const top = rail.scrollTop
        if (gesture.current?.active && dragY.current !== null) setDropAt(insertionAt(dragY.current))
        const next = thumbnailWindow(offsets, top, rail.clientHeight)
        const focused = document.activeElement as HTMLElement | null
        if (focused?.classList.contains('thumb')) {
          const index = session.pages.findIndex((p) => p.id === focused.dataset.pageId)
          if (index < next.start || index >= next.end) rail.focus({ preventScroll: true })
        }
        setViewport((v) => ({ ...v, top }))
      }}
      onKeyDown={(e) => {
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'PageDown', 'PageUp', 'Enter', ' '].includes(e.key)) return
        e.preventDefault()
        const target = e.target as HTMLElement
        const focusedIndex = target.classList.contains('thumb')
          ? session.pages.findIndex((p) => p.id === target.dataset.pageId)
          : session.pages.findIndex((p) => p.id === currentId)
        const i = focusedIndex >= 0 ? focusedIndex : thumbnailAt(offsets, viewport.top)
        if (e.key === 'Enter' || e.key === ' ') {
          const page = session.pages[i]
          if (page) choose(page.id, e)
          return
        }
        const step = Math.max(1, Math.floor(viewport.height / Math.max(1, offsets[i + 1] - offsets[i])))
        keyPage(e.key === 'Home' ? 0 : e.key === 'End' ? session.pages.length - 1 :
          i + (e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : e.key === 'PageDown' ? step : -step),
          e.shiftKey ? 'range' : 'single')
      }}
      onPointerMove={(e) => {
        const pending = gesture.current
        if (!pending || pending.pointer !== e.pointerId) return
        if (!(e.buttons & 1)) { clearDrag(); return }
        if (!pending.active) {
          if (Math.hypot(e.clientX - pending.x, e.clientY - pending.y) < 6) return
          pending.active = true
          // The rail survives when a card scrolls out of the rendered window.
          e.currentTarget.setPointerCapture(e.pointerId)
          setDragPage(pending.page)
        }
        e.preventDefault()
        const bounds = e.currentTarget.getBoundingClientRect()
        const inColumn = e.clientX >= bounds.left && e.clientX < bounds.right
        dragY.current = inColumn ? Math.max(bounds.top, Math.min(bounds.bottom - 1, e.clientY)) : null
        setDropAt(dragY.current === null ? null : insertionAt(dragY.current))
      }}
      onPointerCancel={clearDrag}
      onLostPointerCapture={clearDrag}
      onPointerUp={(e) => {
        const pending = gesture.current
        if (!pending || pending.pointer !== e.pointerId) return
        const bounds = e.currentTarget.getBoundingClientRect()
        const inside = e.clientX >= bounds.left && e.clientX < bounds.right &&
          e.clientY >= bounds.top && e.clientY < bounds.bottom
        clearDrag()
        if (pending.active && inside) onReorder(pending.ids, insertionAt(e.clientY))
      }}
    >
      {mounted.map((i, ordinal) => {
        const page = session.pages[i]
        const gap = offsets[i] - (ordinal ? offsets[mounted[ordinal - 1] + 1] : 0)
        const label = formatBinderPageLabel(session, i)
        const pageMarks = marks.get(page.id) ?? []
        // The rail is where review coverage is read at a glance, so a status
        // shows as the frame colour rather than another badge to hunt for.
        const status = statusOf(session, page.id)
        const geometry = thumbnailGeometry(page, viewport.width)
        return (
        <Fragment key={page.id}>
        {gap > 0 && <div className="thumb-spacer" aria-hidden="true" style={{ height: gap }} />}
        <div
          id={`thumb-${page.id}`}
          data-page-id={page.id}
          role="option"
          aria-posinset={i + 1}
          aria-setsize={session.pages.length}
          aria-label={`Physical page ${i + 1}${label && label !== String(i + 1) ? `, label ${label}` : ''}${status ? `, ${status.label}` : ''}`}
          aria-selected={selected.has(page.id)}
          tabIndex={currentId === page.id || (!currentId && i === 0) ? 0 : -1}
          className={[
            'thumb',
            selected.has(page.id) ? 'is-selected' : '',
            currentId === page.id ? 'is-current' : '',
            dropAt === i ? 'drop-before' : '',
            dropAt === session.pages.length && i === session.pages.length - 1 ? 'drop-after' : ''
          ]
            .filter(Boolean)
            .join(' ')}
          style={{ height: geometry.slotHeight + ROW_CHROME - 8 }}
          title={`${pageProvenance(session, page)}${page.rotate ? ` · rotated ${page.rotate}°` : ''}${page.crop ? ' · cropped' : ''}${
            pageMarks.length ? ` · ${pageMarks.length} mark${pageMarks.length === 1 ? '' : 's'}` : ''
          }${status ? ` · ${status.label}` : ''}`}
          onPointerDown={(e) => {
            if (e.pointerType !== 'mouse' || e.button !== 0 || !e.isPrimary) return
            gesture.current = { pointer: e.pointerId, page: page.id, ids: dragIds(page.id),
              x: e.clientX, y: e.clientY, active: false }
          }}
          onClick={(e) => choose(page.id, e)}
          onContextMenu={(e) => {
            if (!onRotate && !onDelete) return
            e.preventDefault()
            e.stopPropagation()
            const ids = thumbnailContextTargetIds(
              session.pages.map((p) => p.id),
              selected,
              page.id
            )
            if (!ids.length) return
            if (!selected.has(page.id)) onSelect(page.id, 'single')
            const menuW = 210
            const menuH = 128
            const viewW = window.visualViewport?.width ?? window.innerWidth
            const viewH = window.visualViewport?.height ?? window.innerHeight
            const left = Math.max(8, Math.min(e.clientX, viewW - menuW - 8))
            const top = Math.max(8, Math.min(e.clientY, viewH - menuH - 8))
            setContextMenu({ ids, left, top, returnPageId: page.id })
          }}
        >
          <div className="thumb-sheet-slot" style={{ height: geometry.slotHeight }}>
          <div
            className="thumb-frame"
            style={{ width: geometry.sheetWidth, height: geometry.sheetHeight,
              boxShadow: status ? `0 0 0 2px ${SHAPE_COLORS[status.color]}` : undefined }}
          >
            <Thumb session={session} page={page} />
            {pageMarks.length > 0 && <MarkDots marks={pageMarks} />}
          </div>
          </div>
          <div className="thumb-meta">
            <span className="thumb-num">{i + 1}</span>
            {label && label !== String(i + 1) && <span className="thumb-logical-label" title={`Page label ${label}`}>{label}</span>}
            {status && (
              <span
                className="thumb-status"
                style={{ background: SHAPE_COLORS[status.color] }}
                title={status.label}
              />
            )}
            {pageMarks.length > 0 && (
              <span className="thumb-marks-count">✓{pageMarks.length}</span>
            )}
            {page.rotate !== 0 && <span className="thumb-badge">{page.rotate}°</span>}
            {page.crop && <span className="thumb-badge">cropped</span>}
          </div>
        </div>
        </Fragment>
        )
      })}
      {mounted.length > 0 && <div className="thumb-spacer" aria-hidden="true"
        style={{ height: offsets[session.pages.length] - offsets[mounted[mounted.length - 1] + 1] }} />}
      {contextMenu && (
        <div
          ref={contextMenuRef}
          className="thumb-context-menu"
          role="menu"
          aria-label={`Page actions for ${contextMenu.ids.length} page${contextMenu.ids.length === 1 ? '' : 's'}`}
          style={{ left: contextMenu.left, top: contextMenu.top }}
          onKeyDown={(event) => {
            const list = Array.from(
              contextMenuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []
            )
            if (!list.length) return
            if (!event.metaKey && !event.ctrlKey && !event.altKey) event.stopPropagation()
            const at = list.indexOf(document.activeElement as HTMLElement)
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              list[at < 0 ? 0 : (at + 1) % list.length]?.focus()
            } else if (event.key === 'ArrowUp') {
              event.preventDefault()
              list[at <= 0 ? list.length - 1 : at - 1]?.focus()
            } else if (event.key === 'Home') {
              event.preventDefault()
              list[0]?.focus()
            } else if (event.key === 'End') {
              event.preventDefault()
              list[list.length - 1]?.focus()
            } else if (event.key === 'Tab') {
              closeContextMenu(true)
            }
          }}
        >
          {onRotate && (
            <>
              <button
                type="button"
                role="menuitem"
                tabIndex={-1}
                className="thumb-context-item"
                onClick={() => {
                  const ids = contextMenu.ids
                  closeContextMenu(true)
                  onRotate(ids, -90)
                }}
              >
                <span>Rotate left 90°</span>
                <span className="thumb-context-key" aria-hidden="true">[</span>
              </button>
              <button
                type="button"
                role="menuitem"
                tabIndex={-1}
                className="thumb-context-item"
                onClick={() => {
                  const ids = contextMenu.ids
                  closeContextMenu(true)
                  onRotate(ids, 90)
                }}
              >
                <span>Rotate right 90°</span>
                <span className="thumb-context-key" aria-hidden="true">]</span>
              </button>
            </>
          )}
          {onCrop && (
            <button
              type="button"
              role="menuitem"
              tabIndex={-1}
              className="thumb-context-item"
              onClick={() => {
                const ids = contextMenu.ids
                closeContextMenu(true)
                onCrop(ids)
              }}
            >
              <span>Crop {contextMenu.ids.length === 1 ? 'page' : `${contextMenu.ids.length} pages`}…</span>
            </button>
          )}
          {onRotate && onDelete && <div className="thumb-context-sep" role="separator" />}
          {onDelete && (
            <button
              type="button"
              role="menuitem"
              tabIndex={-1}
              className="thumb-context-item is-danger"
              onClick={() => {
                const ids = contextMenu.ids
                closeContextMenu(true)
                onDelete(ids)
              }}
            >
              <span>
                Delete {contextMenu.ids.length === 1 ? 'page' : `${contextMenu.ids.length} pages`}
              </span>
              <span className="thumb-context-key" aria-hidden="true">{DELETE_KEY}</span>
            </button>
          )}
        </div>
      )}
    </div>
  )
}
