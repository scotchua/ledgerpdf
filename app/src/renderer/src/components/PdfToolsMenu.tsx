import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'

export interface PdfToolItem {
  /** Stable class so scripts and styles can find the command. */
  className: string
  label: string
  title?: string
  /** Shown on the right of the item, for example "⌘⇧U". */
  shortcut?: string
  /** `aria-keyshortcuts` value, for example "Control+Shift+U Meta+Shift+U". */
  keyShortcuts?: string
  /** Extra data attributes for the item, for example the locate-original marker. */
  attributes?: Record<string, string>
  onSelect: () => void
}

interface Placement {
  left: number
  top: number
  width: number
  maxHeight: number
}

const GAP = 4
const EDGE = 8
const WIDTH = 300

/**
 * Find the next menu item whose label starts with the typed character,
 * wrapping around from the currently focused item (WAI-ARIA menu type-ahead).
 */
export function findTypeaheadItem(labels: readonly string[], currentIndex: number, key: string): number | null {
  if (key.length !== 1 || !key.trim()) return null
  const needle = key.toLowerCase()
  const count = labels.length
  if (!count) return null
  for (let step = 1; step <= count; step++) {
    const idx = ((currentIndex < 0 ? -1 : currentIndex) + step) % count
    if (labels[idx].trim().toLowerCase().startsWith(needle)) return idx
  }
  return null
}

function focusMenuItem(menu: HTMLElement, item: HTMLElement): void {
  item.focus({ preventScroll: true })
  const bounds = item.getBoundingClientRect()
  const top = menu.getBoundingClientRect().top + menu.clientTop
  const bottom = top + menu.clientHeight
  if (bounds.top < top) menu.scrollTop += Math.floor(bounds.top - top)
  else if (bounds.bottom > bottom) menu.scrollTop += Math.ceil(bounds.bottom - bottom)
}

/**
 * PDF tools: every PDF utility command that used to be its own button in the
 * binder review row.
 *
 * The row has to keep Find, Edit a copy and Review binder (with its count)
 * visible at narrow desktop widths, so the other commands live behind one menu
 * button. Nothing was removed: each item runs the same handler the old button
 * ran, and the keyboard shortcuts are handled by App as before.
 *
 * The panel is `position: fixed` and placed from the trigger's rectangle, then
 * clamped to the viewport. A fixed panel cannot be clipped by the row, cannot
 * add a scroll bar to the app, and stays on screen when the row has wrapped or
 * the window is narrow. If it does not fit below the trigger it opens above,
 * and a very short window scrolls inside the panel.
 *
 * Focus: opening moves focus to the first item. Escape and a chosen item put
 * focus back on the trigger BEFORE the action starts, so the dialog that
 * follows records a live element and can return there when it closes (the
 * item itself is unmounted with the menu).
 */
export function PdfToolsMenu({
  items,
  triggerAttributes
}: {
  items: PdfToolItem[]
  triggerAttributes?: Record<string, string>
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [placement, setPlacement] = useState<Placement | null>(null)
  const wrap = useRef<HTMLSpanElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const focusOnOpen = useRef<'first' | 'last'>('first')
  const menuId = useId()

  const close = useCallback((restoreFocus: boolean) => {
    setOpen(false)
    if (restoreFocus) trigger.current?.focus({ preventScroll: true })
  }, [])

  const place = useCallback(() => {
    const anchor = trigger.current
    const box = panel.current
    if (!anchor || !box) return
    const view = window.visualViewport
    const viewW = view?.width ?? window.innerWidth
    const viewH = view?.height ?? window.innerHeight
    const rect = anchor.getBoundingClientRect()
    const width = Math.max(0, Math.min(WIDTH, viewW - 2 * EDGE))
    const left = Math.max(EDGE, Math.min(rect.left, viewW - width - EDGE))
    const natural = box.scrollHeight
    const below = viewH - rect.bottom - GAP - EDGE
    const above = rect.top - GAP - EDGE
    const useAbove = natural > below && above > below
    const room = Math.max(80, useAbove ? above : below)
    const height = Math.min(natural, room)
    const top = useAbove ? Math.max(EDGE, rect.top - GAP - height) : rect.bottom + GAP
    setPlacement((prev) =>
      prev && prev.left === left && prev.top === top && prev.width === width && prev.maxHeight === room
        ? prev
        : { left, top, width, maxHeight: room }
    )
  }, [])

  useLayoutEffect(() => {
    if (!open) {
      setPlacement(null)
      return
    }
    place()
  }, [open, place, items.length])

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent): void => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        close(true)
      }
    }
    const reflow = (): void => place()
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc, true)
    window.addEventListener('resize', reflow)
    window.addEventListener('scroll', reflow, true)
    window.visualViewport?.addEventListener('resize', reflow)
    return () => {
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('keydown', esc, true)
      window.removeEventListener('resize', reflow)
      window.removeEventListener('scroll', reflow, true)
      window.visualViewport?.removeEventListener('resize', reflow)
    }
  }, [open, close, place])

  // Move focus into the menu once it has been placed.
  useEffect(() => {
    if (!open || !placement) return
    const list = panel.current?.querySelectorAll<HTMLElement>('[role="menuitem"]')
    if (!list?.length || !panel.current) return
    if (panel.current?.contains(document.activeElement)) return
    focusMenuItem(panel.current, focusOnOpen.current === 'last' ? list[list.length - 1] : list[0])
  }, [open, placement])

  const moveFocus = (e: React.KeyboardEvent): void => {
    const list = Array.from(panel.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])
    if (!list.length || !panel.current) return
    // Keep binder shortcuts available while the menu owns typing and navigation.
    if (!e.metaKey && !e.ctrlKey && !e.altKey) e.stopPropagation()
    if (['ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown'].includes(e.key)) {
      e.stopPropagation()
      e.preventDefault()
      return
    }
    const at = list.indexOf(document.activeElement as HTMLElement)
    let next: number | null = null
    if (e.key === 'ArrowDown') next = at < 0 ? 0 : (at + 1) % list.length
    else if (e.key === 'ArrowUp') next = at <= 0 ? list.length - 1 : at - 1
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = list.length - 1
    else if (!e.metaKey && !e.ctrlKey && !e.altKey) {
      next = findTypeaheadItem(items.map((item) => item.label), at, e.key)
    }
    if (next !== null) {
      e.stopPropagation()
      e.preventDefault()
      focusMenuItem(panel.current, list[next])
      return
    }
    if (e.key === 'Tab') {
      // Hand Tab to the trigger so the next stop is its neighbour, not <body>.
      close(true)
    }
  }

  const openFrom = (where: 'first' | 'last'): void => {
    focusOnOpen.current = where
    setOpen(true)
  }

  return (
    <span className="pdf-tools" ref={wrap}>
      <button
        ref={trigger}
        type="button"
        className={`pdf-tools-trigger${open ? ' on' : ''}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        title="Compare, inspect, fill, create a fillable PDF, extract, make searchable, redact or locate an original"
        {...triggerAttributes}
        onClick={() => (open ? close(false) : openFrom('first'))}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            e.stopPropagation()
            openFrom('first')
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            e.stopPropagation()
            openFrom('last')
          }
        }}
      >
        PDF tools <span aria-hidden="true">▾</span>
      </button>
      {open && (
        <div
          ref={panel}
          id={menuId}
          className="pdf-tools-menu"
          role="menu"
          aria-label="PDF tools"
          onKeyDown={moveFocus}
          style={
            placement
              ? { left: placement.left, top: placement.top, width: placement.width, maxHeight: placement.maxHeight }
              : { visibility: 'hidden' }
          }
        >
          {items.map((item) => (
            <button
              key={item.className}
              type="button"
              role="menuitem"
              tabIndex={-1}
              className={`pdf-tools-item ${item.className}`}
              title={item.title}
              aria-keyshortcuts={item.keyShortcuts}
              {...item.attributes}
              onClick={() => {
                // Park focus on the trigger first: this item unmounts with the
                // menu, and the workspace it starts records the focused element.
                close(true)
                item.onSelect()
              }}
            >
              <span className="pdf-tools-item-name">{item.label}</span>
              {item.shortcut && <span className="pdf-tools-item-key" aria-hidden="true">{item.shortcut}</span>}
            </button>
          ))}
        </div>
      )}
    </span>
  )
}
