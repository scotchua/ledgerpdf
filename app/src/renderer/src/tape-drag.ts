/**
 * Pointer tracking for dragging a calculator tape, kept free of React and the
 * DOM so the lifecycle can be verified headlessly.
 *
 * The drag belongs to the pointer that pressed. Events from any other pointer
 * are ignored, and every path out (release, cancellation, disposal on unmount)
 * removes all three window handlers. A press that never travels is a tap.
 */

export interface DragHost {
  addEventListener(type: string, listener: (event: PointerLike) => void): void
  removeEventListener(type: string, listener: (event: PointerLike) => void): void
}

export interface PointerLike {
  pointerId: number
  clientX: number
  clientY: number
}

export interface TapeDragHandlers<T> {
  /** Called once, when the pointer first travels far enough to be a drag. */
  begin: () => T
  move: (gesture: T, event: PointerLike) => void
  /** `cancel` is true when the system cancelled the pointer. */
  end: (gesture: T, cancel: boolean) => void
  /** The press was released without travelling. */
  tap: () => void
  /** Handlers are gone; the tracker can be forgotten. */
  settled?: () => void
}

export const TAPE_DRAG_THRESHOLD = 3

/** Returns a disposer for unmount; it ends an active drag without cancelling it. */
export function trackTapeDrag<T>(host: DragHost, start: PointerLike, handlers: TapeDragHandlers<T>): () => void {
  let gesture: { value: T } | null = null
  let live = true

  const stop = (): void => {
    live = false
    host.removeEventListener('pointermove', onMove)
    host.removeEventListener('pointerup', onUp)
    host.removeEventListener('pointercancel', onCancel)
    handlers.settled?.()
  }
  const onMove = (event: PointerLike): void => {
    if (!live || event.pointerId !== start.pointerId) return
    if (!gesture) {
      if (Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) < TAPE_DRAG_THRESHOLD) return
      gesture = { value: handlers.begin() }
    }
    handlers.move(gesture.value, event)
  }
  const onUp = (event: PointerLike): void => {
    if (!live || event.pointerId !== start.pointerId) return
    stop()
    if (gesture) handlers.end(gesture.value, false)
    else handlers.tap()
  }
  const onCancel = (event: PointerLike): void => {
    if (!live || event.pointerId !== start.pointerId) return
    stop()
    if (gesture) handlers.end(gesture.value, true)
  }

  host.addEventListener('pointermove', onMove)
  host.addEventListener('pointerup', onUp)
  host.addEventListener('pointercancel', onCancel)

  return () => {
    if (!live) return
    stop()
    if (gesture) handlers.end(gesture.value, false)
  }
}
