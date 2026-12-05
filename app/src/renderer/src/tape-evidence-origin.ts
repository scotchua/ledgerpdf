import type { Tape, TapeEntry } from './session'

/**
 * The control a reviewer used to follow an evidence link. Captured by tape and
 * line position (plus the entry object itself), never by amount or rectangle,
 * because two lines can point at the very same printed figure.
 */
export interface TapeEvidenceOrigin {
  tapeId: string
  index: number
  entry: TapeEntry
  surface: 'card' | 'review' | 'row'
}

/** Still the same line on the same tape? Anything changed or removed fails safe. */
export function evidenceOriginCurrent(tape: Tape | undefined, origin: TapeEvidenceOrigin | null): boolean {
  return !!tape && !!origin && tape.id === origin.tapeId &&
    tape.entries[origin.index] === origin.entry && !!origin.entry.source
}

/** Minimal element surface so the picker can be checked without a DOM. */
export interface OriginControl {
  dataset: { originTape?: string; originLine?: string; originSurface?: string }
  getClientRects(): { length: number }
}

/**
 * The originating control, only if it is rendered. A responsive variant that
 * is display:none (no client rects) is never chosen, and a different line is
 * never substituted. Prefers the surface the reviewer actually used.
 */
export function pickOriginControl<T extends OriginControl>(
  controls: Iterable<T>, origin: TapeEvidenceOrigin, isShown: (el: T) => boolean = (el) => el.getClientRects().length > 0
): T | null {
  const matches = Array.from(controls).filter((el) =>
    el.dataset.originTape === origin.tapeId && el.dataset.originLine === String(origin.index) && isShown(el))
  return matches.find((el) => el.dataset.originSurface === origin.surface) ?? matches[0] ?? null
}
