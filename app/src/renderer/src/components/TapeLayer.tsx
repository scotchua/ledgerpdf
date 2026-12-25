import { useEffect, useRef } from 'react'
import { trackTapeDrag, type DragHost } from '../tape-drag'
import type { TapeEvidenceOrigin } from '../tape-evidence-origin'
import { centerOnPage } from '../mark-layout'
import {
  TAPE_CHAR_W,
  TAPE_FONT_SIZE,
  tapeMetrics,
  TAPE_PAD,
  TAPE_TITLE_MAX_LEN,
  formatAmount,
  parseAmount,
  tapeLines,
  tapeTotal,
  type Tape,
  type TapeOp,
  type TapeSource
} from '../session'

/**
 * The caption field. One focus is one undo step: the field reports where the
 * gesture starts and ends, and ends it if it unmounts while still focused
 * (a removed element does not blur).
 */
function TapeCaption({ id, value, fontSize, height, onBegin, onChange, onEnd }: {
  id: string
  value: string
  fontSize: number
  height: number
  onBegin: (id: string) => void
  onChange: (id: string, title: string) => void
  onEnd: (id: string) => void
}): React.JSX.Element {
  const end = useRef(onEnd)
  end.current = onEnd
  useEffect(() => () => end.current(id), [id])
  return (
    <input
      className="tape-title-input"
      value={value}
      maxLength={TAPE_TITLE_MAX_LEN}
      placeholder="caption…"
      style={{ fontSize, height }}
      onFocus={() => onBegin(id)}
      onChange={(e) => onChange(id, e.target.value)}
      onBlur={() => onEnd(id)}
    />
  )
}

/**
 * Calculator tapes, drawn on top of the page.
 *
 * The card is built from the model's `tapeLines()` — the same strings the
 * engine draws in Courier — so the preview and the exported PDF cannot drift.
 *
 * Keying is a 10-key adding machine, the muscle memory every preparer already
 * has: digits key into the current line, `+`/Enter commits it as an addition,
 * `-` commits it as a subtraction, ⌫ takes back the keystroke and then the last
 * line, Esc puts the tape down.
 */
export function TapeLayer({
  tapes,
  width,
  height,
  scale,
  activeId,
  armed,
  buffer,
  pendingOp,
  onActivate,
  onKey,
  onBeginMove,
  onMove,
  onEndMove,
  onBeginTitle,
  onTitle,
  onEndTitle,
  onDelete,
  onJumpSource
}: {
  tapes: Tape[]
  width: number
  height: number
  /** Effective zoom: CSS pixels per PDF point. */
  scale: number
  activeId: string | null
  /** Any armed tool: while one is armed, tapes let the pointer through. */
  armed: unknown
  /** What is mid-keying. Owned by App so the keypad and the card agree. */
  buffer: string
  pendingOp: TapeOp
  onActivate: (id: string | null) => void
  onKey: (key: string) => void
  /** A drag has travelled far enough to count. Returns the gesture to move and end. */
  onBeginMove: (id: string) => symbol
  onMove: (gesture: symbol, nx: number, ny: number) => void
  onEndMove: (gesture: symbol, cancel: boolean) => void
  /** One focus in the caption field is one gesture. */
  onBeginTitle: (id: string) => void
  onTitle: (id: string, title: string) => void
  onEndTitle: (id: string) => void
  onDelete: (id: string) => void
  onJumpSource: (source: TapeSource, origin?: TapeEvidenceOrigin) => void
}): React.JSX.Element {
  const box = useRef<HTMLDivElement>(null)
  const cardRef = useRef<HTMLDivElement>(null)
  const dragging = useRef<(() => void) | null>(null)
  // Handlers outlive a render; read the latest through a ref.
  const latest = useRef({ onActivate, onBeginMove, onMove, onEndMove })
  latest.current = { onActivate, onBeginMove, onMove, onEndMove }

  // Unmounting mid-drag must not leave window handlers behind.
  useEffect(() => () => dragging.current?.(), [])

  // Keying should start the moment a tape is placed — no click to focus first.
  useEffect(() => {
    if (activeId && cardRef.current && !cardRef.current.contains(document.activeElement)) cardRef.current.focus()
  }, [activeId])

  /**
   * Hand off to the keypad's single position editor for the selected tape.
   * Closed: activate its native trigger (opens and focuses the field). Already
   * open: activating would toggle it shut, so focus the field directly.
   */
  const openPositionEditor = (): void => {
    const toggle = document.querySelector<HTMLButtonElement>('.keypad .kp-position-toggle')
    if (!toggle) return
    if (toggle.getAttribute('aria-expanded') !== 'true') {
      toggle.click()
      return
    }
    const region = toggle.getAttribute('aria-controls')
    const panel = region ? document.getElementById(region) : toggle.parentElement
    const field = panel?.querySelector<HTMLElement>('input, select, textarea')
    if (field) field.focus()
  }

  /**
   * Same handoff for the keypad's reviewed paste field. Closed: activate its
   * native trigger (validates, opens, focuses). Open: focus the field, never
   * toggle it shut. A disabled trigger (footed tape) is left alone.
   */
  const openPasteEditor = (): void => {
    const toggle = document.querySelector<HTMLButtonElement>('.keypad .kp-paste-toggle')
    if (!toggle || toggle.disabled) return
    if (toggle.getAttribute('aria-expanded') !== 'true') {
      toggle.click()
      return
    }
    const region = toggle.getAttribute('aria-controls')
    const panel = region ? document.getElementById(region) : toggle.parentElement
    const field = panel?.querySelector<HTMLElement>('textarea')
    if (field) field.focus()
  }

  const toNorm = (clientX: number, clientY: number): { nx: number; ny: number } => {
    const r = box.current!.getBoundingClientRect()
    return {
      nx: Math.min(1, Math.max(0, (clientX - r.left) / r.width)),
      ny: Math.min(1, Math.max(0, (clientY - r.top) / r.height))
    }
  }

  /**
   * Pointer down could be a drag or a click-to-focus. Treat it as a drag only
   * once it actually moves, so tapping a tape to key into it never nudges it.
   */
  const startDrag = (e: React.PointerEvent, id: string): void => {
    if ((e.target as HTMLElement).closest('input, button')) return
    e.stopPropagation()
    e.preventDefault()
    // One pointer owns the drag; a second finger cannot start another.
    if (dragging.current) return
    const host: DragHost = {
      addEventListener: (type, listener) => window.addEventListener(type, listener as unknown as EventListener),
      removeEventListener: (type, listener) => window.removeEventListener(type, listener as unknown as EventListener)
    }
    dragging.current = trackTapeDrag<symbol>(
      host,
      { pointerId: e.pointerId, clientX: e.clientX, clientY: e.clientY },
      {
        begin: () => latest.current.onBeginMove(id),
        move: (gesture, ev) => {
          if (!box.current) return
          const { nx, ny } = toNorm(ev.clientX, ev.clientY)
          latest.current.onMove(gesture, nx, ny)
        },
        end: (gesture, cancel) => latest.current.onEndMove(gesture, cancel),
        tap: () => latest.current.onActivate(id),
        settled: () => { dragging.current = null }
      }
    )
  }

  return (
    <div className="tapelayer" ref={box} style={{ width, height }}>
      {tapes.map((tape) => {
        const active = tape.id === activeId
        const hasTitle = !!tape.title?.trim()
        const rows = tapeLines(tape)
        // The line being keyed, rendered in the same columns as a committed one.
        // Only while something is actually being keyed — an empty buffer must
        // not add a phantom 0.00 line to the card.
        const pending = active && buffer
          ? tapeLines({
              ...tape,
              title: undefined,
              entries: [...tape.entries, { value: parseAmount(buffer) ?? 0, op: pendingOp }]
            })[tape.entries.length + 1]
          : null
        const cols = Math.max(...rows.map((r) => r.length), pending?.length ?? 0, 8)
        // Per-tape size, defaulting to the constant. Metrics come from the
        // shared helper so the card here matches the one the engine draws.
        const m = tapeMetrics(tape.size)
        const fs = (tape.size ?? TAPE_FONT_SIZE) * scale
        const all = hasTitle ? rows.slice(1) : rows
        // Header and committed entries precede the total. A footing adds a
        // variance row after it, and a linked stated total adds one before
        // that, so the last row is not always Total.
        // Keep pending entry above Total and keep each source row at its
        // printed index regardless of whether variance is shown.
        const body = all.slice(0, tape.entries.length + 1)
        const totalRow = all[tape.entries.length + 1]
        const afterTotal = all.slice(tape.entries.length + 2)
        // The size of the card really drawn here, in points, caption field and
        // the line being keyed included. The export keeps a tape whole on the
        // page, so the card moves in from an edge the same way. The stored
        // position is left alone.
        const rowCount = all.length + (active || hasTitle ? 1 : 0) + (pending ? 1 : 0)
        const cardW = cols * m.charW + 2 * m.pad
        const cardH = rowCount * m.lineH + 2 * m.pad
        const at = centerOnPage(tape.nx, tape.ny, cardW, cardH, width / scale, height / scale)
        const rowStyle = { height: m.lineH * scale }

        return (
          <div
            key={tape.id}
            ref={active ? cardRef : undefined}
            className={`tape${active ? ' is-active' : ''}`}
            tabIndex={0}
            role="group"
            aria-label={`Calculator tape, total ${formatAmount(tapeTotal(tape.entries))}`}
            style={{
              left: `${at.nx * 100}%`,
              top: `${at.ny * 100}%`,
              // Width from the same character advance the engine uses, so the
              // card can't be one size here and another in the PDF.
              width: cardW * scale,
              height: cardH * scale,
              padding: m.pad * scale,
              fontSize: fs,
              lineHeight: `${m.lineH * scale}px`,
              pointerEvents: armed ? 'none' : 'auto'
            }}
            onPointerDown={(e) => startDrag(e, tape.id)}
            onKeyDown={(e) => {
              if ((e.target as HTMLElement).tagName === 'BUTTON') {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.stopPropagation()
                  return
                }
              }
              if ((e.target as HTMLElement).tagName === 'INPUT') {
                if (e.key === 'Enter' || e.key === 'Escape') {
                  e.stopPropagation()
                  cardRef.current?.focus()
                }
                return
              }
              // The tape owns the plain keys while it is active. Shortcuts
              // with a modifier (save, undo, open) and Tab keep going to the
              // window, or Ctrl+S right after keying a tape did nothing.
              if (e.metaKey || e.ctrlKey || e.key === 'Tab') return
              e.stopPropagation()
              e.preventDefault()
              onKey(e.key)
            }}
            onFocus={() => !active && onActivate(tape.id)}
          >
            {active && (
              <button
                type="button"
                className="tape-position-skip"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation()
                  openPositionEditor()
                }}
              >
                Position this tape
              </button>
            )}
            {active && !tape.footing && (
              <button
                type="button"
                className="tape-position-skip tape-paste-skip"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation()
                  openPasteEditor()
                }}
              >
                Paste amounts into this tape
              </button>
            )}
            {active && (
              <button
                type="button"
                className="tape-position-skip tape-copy-skip"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation()
                  // Navigation only: focus the real button. Never click or copy.
                  document.querySelector<HTMLButtonElement>('.keypad [data-tape-copy-rows]')?.focus()
                }}
              >
                Go to Copy rows
              </button>
            )}
            {active ? (
              <>
                <TapeCaption
                  id={tape.id}
                  value={tape.title ?? ''}
                  fontSize={fs}
                  height={m.lineH * scale}
                  onBegin={onBeginTitle}
                  onChange={onTitle}
                  onEnd={onEndTitle}
                />
                {/* `maxLength` alone stops accepting keystrokes and says
                    nothing, so a caption typed past the cap is silently
                    shortened: "Peña & Fuentes — §1031 exchange" was stored as
                    "…§1031 excha" with no indication. On a workpaper the
                    caption is what a reviewer reads to know what was footed,
                    and one that quietly means something narrower than what the
                    preparer wrote is the same class of defect as a mark with
                    no author. The cap stays — it is what keeps the drawn card
                    from growing off the page — but it announces itself. */}
                {(tape.title ?? '').length >= TAPE_TITLE_MAX_LEN && (
                  <div className="tape-title-full" role="status">
                    caption full · {TAPE_TITLE_MAX_LEN} characters
                  </div>
                )}
              </>
            ) : (
              hasTitle && <div className="tape-line tape-title" style={rowStyle}>{tape.title}</div>
            )}
            {body.map((r, i) => {
              const source = i > 0 ? tape.entries[i - 1]?.source : undefined
              return source ? <button key={i} type="button" className="tape-line tape-linked-line" style={rowStyle}
                title={`Show printed figure ${source.text}`} aria-label={`Line ${i}, show printed figure ${source.text}`}
                data-origin-tape={tape.id} data-origin-line={i - 1} data-origin-surface="card"
                onPointerDown={(event) => event.stopPropagation()}
                onClick={(event) => {
                  event.stopPropagation()
                  onJumpSource(source, { tapeId: tape.id, index: i - 1, entry: tape.entries[i - 1], surface: 'card' })
                }}>{r}</button>
                : <div key={i} className="tape-line" style={rowStyle}>{r}</div>
            })}
            {pending && (
              <div className="tape-line tape-pending" style={rowStyle}>
                {pending}
                <span className="tape-caret" />
              </div>
            )}
            <div className="tape-line tape-total" style={rowStyle}>{totalRow}</div>
            {afterTotal.map((r, i) => (
              <div key={`after-${i}`} className="tape-line tape-variance" style={rowStyle}>{r}</div>
            ))}
            {active && (
              <button
                className="tape-close"
                title="Delete this tape"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={() => onDelete(tape.id)}
              >
                ×
              </button>
            )}
          </div>
        )
      })}
    </div>
  )
}
