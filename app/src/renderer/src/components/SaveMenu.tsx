import { useEffect, useLayoutEffect, useRef, useState } from 'react'

const EDGE = 8

/** Save asks before it replaces the current binder. Keep editable copies and permanent
 * send-out copies separate so their consequences are visible before picking a file. */
export function SaveMenu({
  onSave,
  onSaveAs,
  onSaveOver,
  originalName,
  onSendOut,
  disabled,
  saveHint,
  sendHint
}: {
  onSave: () => void
  onSaveAs: () => void
  /** Replaces the PDF this document was opened from. Absent when there is none. */
  onSaveOver?: () => void
  originalName?: string
  onSendOut: () => void
  disabled: boolean
  saveHint: string
  sendHint: string
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLSpanElement>(null)
  const caret = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)

  // The menu hangs from its right edge. When the toolbar has wrapped, this
  // button sits near the LEFT of the window and the panel ran off that side,
  // so move it back by whatever is outside the window.
  useLayoutEffect(() => {
    if (!open) return
    const place = (): void => {
      const box = panel.current
      if (!box) return
      box.style.transform = ''
      const { left, right } = box.getBoundingClientRect()
      const shift = left < EDGE ? EDGE - left : Math.min(0, document.documentElement.clientWidth - EDGE - right)
      if (shift) box.style.transform = `translateX(${Math.round(shift)}px)`
    }
    place()
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open])

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent): void => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        caret.current?.focus()
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc, true)
    return () => {
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('keydown', esc, true)
    }
  }, [open])

  return (
    <span className="savemenu" ref={wrap}>
      <button className="primary sm-main" onClick={onSave} disabled={disabled} title={saveHint}>
        Save
      </button>
      <button
        ref={caret}
        data-send-out-trigger=""
        className={`primary sm-caret${open ? ' on' : ''}`}
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        aria-label="Other save destinations"
        aria-expanded={open}
        title="Save As, save over the original or send out a permanent copy"
        onKeyDown={(event) => {
          if (event.key !== 'ArrowDown') return
          event.preventDefault()
          event.stopPropagation()
          setOpen(true)
          requestAnimationFrame(() => wrap.current?.querySelector<HTMLButtonElement>('.sm-editable')?.focus())
        }}
      >
        ▾
      </button>

      {open && (
        <div className="sm-menu" ref={panel} onKeyDown={(event) => {
          if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
          event.preventDefault()
          event.stopPropagation()
          const items = event.currentTarget.querySelectorAll('button')
          const index = Array.from(items).findIndex(item => item === document.activeElement)
          items[(index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus()
        }}>
          <button
            className="sm-item sm-editable"
            aria-keyshortcuts="Control+Shift+S Meta+Shift+S"
            onClick={() => {
              setOpen(false)
              caret.current?.focus()
              onSaveAs()
            }}
          >
            <span className="sm-item-name">Save As…</span>
            <span className="sm-item-why">Keep marks and tapes editable. Continue working in the new binder.</span>
          </button>
          {onSaveOver && (
            <button
              className="sm-item sm-over"
              onClick={() => {
                setOpen(false)
                caret.current?.focus()
                onSaveOver()
              }}
            >
              <span className="sm-item-name">Save over original…</span>
              <span className="sm-item-why">Replace {originalName ?? 'the PDF you opened'} with what you have open now.</span>
            </button>
          )}
          <button
            className="sm-item"
            onClick={() => {
              setOpen(false)
              // This item unmounts as the menu closes. Park focus on the caret
              // that opened it so the dialog it starts can return there.
              caret.current?.focus()
              onSendOut()
            }}
            title={sendHint}
          >
            <span className="sm-item-name">Save a copy to send out…</span>
            {/* The consequence, not a description. This is the one save in the
                app that cannot be undone by saving again. */}
            <span className="sm-item-why">
              Marks printed on permanently. Cannot be reopened for editing.
            </span>
          </button>
        </div>
      )}
    </span>
  )
}
