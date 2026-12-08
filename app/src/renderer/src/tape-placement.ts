import type { Session, Tape } from './session'
import { beginGesture, finishGesture, stepGesture, type HistoryStacks } from './tape-history'

/**
 * Typed placement for the selected calculator tape, kept free of React so the
 * rules can be verified headlessly.
 *
 * The tape's center is entered as a percentage of the page, measured from the
 * top left, and is bounded exactly as a drag is (0 to 100). Rules the model keeps:
 * - A draft is bound to one tape AND the exact coordinates it was opened on. If
 *   the selection or the placement changes, the draft is stale and is refused.
 * - An axis whose entry still reads as the number that was displayed keeps the
 *   stored coordinate exactly. The field shows a rounded figure, so retyping or
 *   restoring that figure must never round the stored value.
 * - Both axes are one move and one undo step. A cancelled, invalid, stale or
 *   net-zero edit returns the very same session and stacks it was given.
 */

export interface TapePlacementDraft {
  tapeId: string
  /** The exact coordinates the draft was opened on. */
  nx: number
  ny: number
  /** What the fields show, and what the user has typed since. */
  x: string
  y: string
}

export type TapePlacementPlan =
  | { kind: 'stale' }
  | { kind: 'invalid'; axis: 'x' | 'y'; message: string }
  | { kind: 'unchanged' }
  | { kind: 'move'; nx: number; ny: number }

export type TapePlacementOutcome = 'moved' | 'unchanged' | 'stale'

export interface TapePlacementResult {
  outcome: TapePlacementOutcome
  session: Session
  stacks: HistoryStacks
}

/** The percentage a field shows: at most two decimals, no exponent. */
export function placementPercent(coordinate: number): string {
  return String(Math.round(coordinate * 10000) / 100)
}

export function openPlacementDraft(tape: Tape): TapePlacementDraft {
  return { tapeId: tape.id, nx: tape.nx, ny: tape.ny, x: placementPercent(tape.nx), y: placementPercent(tape.ny) }
}

/** True while the draft still describes this tape, where it is now. */
export function placementDraftIsCurrent(draft: TapePlacementDraft, tape: Tape | undefined): boolean {
  return !!tape && tape.id === draft.tapeId && tape.nx === draft.nx && tape.ny === draft.ny
}

const NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)%?$/

function axisValue(text: string, base: number, label: string):
  { ok: true; value: number } | { ok: false; message: string } {
  const entered = text.trim()
  if (!NUMBER.test(entered)) return { ok: false, message: `${label} must be a number from 0 to 100.` }
  const percent = Number(entered.replace(/%$/, ''))
  if (!Number.isFinite(percent)) return { ok: false, message: `${label} must be a number from 0 to 100.` }
  // Reading as the displayed figure means the axis was not changed.
  if (percent === Number(placementPercent(base))) return { ok: true, value: base }
  return { ok: true, value: Math.min(1, Math.max(0, percent / 100)) }
}

export function planPlacement(draft: TapePlacementDraft, tape: Tape | undefined): TapePlacementPlan {
  if (!tape || !placementDraftIsCurrent(draft, tape)) return { kind: 'stale' }
  const x = axisValue(draft.x, tape.nx, 'Horizontal position')
  if (!x.ok) return { kind: 'invalid', axis: 'x', message: x.message }
  const y = axisValue(draft.y, tape.ny, 'Vertical position')
  if (!y.ok) return { kind: 'invalid', axis: 'y', message: y.message }
  return x.value === tape.nx && y.value === tape.ny
    ? { kind: 'unchanged' }
    : { kind: 'move', nx: x.value, ny: y.value }
}

/**
 * Move the tape to `target` as ONE undo step, but only if it still sits where
 * the draft was opened. Nothing else about the tape is touched, so entries,
 * linked evidence rectangles, amounts, footing and exceptions are carried over
 * as they were.
 */
export function placeTapeOnce(
  stacks: HistoryStacks,
  session: Session,
  expected: { tapeId: string; nx: number; ny: number },
  target: { nx: number; ny: number }
): TapePlacementResult {
  const tape = session.tapes?.find((item) => item.id === expected.tapeId)
  if (!tape || tape.nx !== expected.nx || tape.ny !== expected.ny) return { outcome: 'stale', session, stacks }
  const token = Symbol('tape-place')
  const started = beginGesture(token, 'move', expected.tapeId, session)
  const stepped = stepGesture(started, stacks, session, token, { kind: 'move', nx: target.nx, ny: target.ny })
  if (stepped.session === session) return { outcome: 'unchanged', session, stacks }
  const done = finishGesture(stepped.gesture, stepped.stacks, stepped.session, token, false)
  return { outcome: 'moved', session: done.session, stacks: done.stacks }
}
