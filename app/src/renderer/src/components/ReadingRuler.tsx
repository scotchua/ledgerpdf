import { useRef, useState } from 'react'

/** The guide stays on screen while the paper scrolls underneath it. */
export function ReadingRuler({ visible, scroller }: {
  visible: boolean
  scroller: React.RefObject<HTMLDivElement | null>
}): React.JSX.Element {
  const [position, setPosition] = useState(40)
  const track = useRef<HTMLDivElement>(null)
  const drag = useRef<{ id: number; offset: number } | null>(null)
  const moveTo = (percent: number): void => setPosition(Math.max(0, Math.min(100, percent)))

  return (
    <div className="reading-ruler" hidden={!visible}>
      <div className="reading-ruler-track" ref={track}>
        <div className="reading-ruler-line" style={{ top: position + '%' }}>
          <button type="button" role="slider" aria-label="Reading ruler position"
            aria-orientation="vertical" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={Math.round(position)} aria-valuetext={Math.round(position) + '% from top'}
            title="Drag the ruler, or use the up and down arrow keys"
            onWheel={(event) => {
              const sheet = scroller.current
              if (!sheet || event.ctrlKey || event.metaKey) return
              const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? sheet.clientHeight : 1
              sheet.scrollBy(event.deltaX * unit, event.deltaY * unit)
            }}
            onKeyDown={(event) => {
              if (event.ctrlKey || event.metaKey || event.altKey) return
              const step = event.shiftKey ? 10 : 1
              const moves: Record<string, number> = {
                ArrowUp: position - step, ArrowDown: position + step,
                Home: 0, End: 100, PageUp: position - 10, PageDown: position + 10
              }
              if (!Object.hasOwn(moves, event.key)) return
              event.preventDefault()
              event.stopPropagation()
              moveTo(moves[event.key])
            }}
            onPointerDown={(event) => {
              if (!event.isPrimary || event.button !== 0 || !track.current) return
              const bounds = track.current.getBoundingClientRect()
              drag.current = { id: event.pointerId, offset: event.clientY - bounds.top - position * bounds.height / 100 }
              event.currentTarget.setPointerCapture(event.pointerId)
            }}
            onPointerMove={(event) => {
              if (!drag.current || drag.current.id !== event.pointerId || !track.current) return
              const bounds = track.current.getBoundingClientRect()
              if (bounds.height > 0) moveTo(100 * (event.clientY - bounds.top - drag.current.offset) / bounds.height)
            }}
            onLostPointerCapture={() => { drag.current = null }}>
            <span aria-hidden="true">↕</span>
          </button>
        </div>
      </div>
    </div>
  )
}
