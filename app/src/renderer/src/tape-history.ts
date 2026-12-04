import { updateTape, type Session, type Tape } from './session'

/**
 * Undo grouping for calculator-tape captions and drags.
 *
 * A caption edit (one focus) and a drag (one pointer gesture) change the
 * session on every keystroke or pointer move, so the binder stays live, but
 * they share ONE undo step. These are pure transitions over the session and the
 * two history stacks; App owns the refs and feeds them through here.
 *
 * Rules the transitions keep:
 * - The step is created by the first change that actually alters the tape. A
 *   tap, a focus with no typing, or an unchanged value never adds one.
 * - A group is only continued while the session is still the exact object the
 *   group last produced. Any other edit, an agent push, undo or redo breaks it,
 *   even when redo hands back that very object.
 * - If the value returns to where the gesture began, or the gesture is
 *   cancelled, the original session object AND both stacks are restored as
 *   they stood. The step is never "popped and shifted": at the history limit
 *   the oldest undo entry survives.
 * - Only the tape's own value is compared. The binder is never serialized.
 */

export const HISTORY_LIMIT = 50

export type TapeGestureKind = 'move' | 'title'

export type TapeEdit =
  | { kind: 'move'; nx: number; ny: number }
  | { kind: 'title'; title: string }

export interface HistoryStacks {
  past: Session[]
  future: Session[]
}

interface Group {
  /** The session before the gesture's first change. */
  before: Session
  /** The session the gesture last produced. */
  after: Session
  /** The stacks exactly as they stood before the gesture's first change. */
  stacks: HistoryStacks
}

export interface TapeGesture {
  token: symbol
  kind: TapeGestureKind
  id: string
  /** The session this gesture is attached to while it has no group. */
  anchor: Session
  group: Group | null
}

export interface HistoryTransition {
  session: Session
  stacks: HistoryStacks
  /** `null` once the gesture is over. */
  gesture: TapeGesture | null
}

export function beginGesture(token: symbol, kind: TapeGestureKind, id: string, session: Session): TapeGesture {
  return { token, kind, id, anchor: session, group: null }
}

/** True while nothing but this gesture has touched the session. */
export function isLive(gesture: TapeGesture, session: Session): boolean {
  return gesture.group ? gesture.group.after === session : gesture.anchor === session
}

const tapeOf = (session: Session, id: string): Tape | undefined => session.tapes?.find((t) => t.id === id)
const clamp = (n: number): number => Math.min(1, Math.max(0, n))

/** The session with the edit applied, or `prev` itself when nothing would change. */
function edited(prev: Session, id: string, edit: TapeEdit): Session {
  const tape = tapeOf(prev, id)
  if (!tape) return prev
  if (edit.kind === 'title') {
    return (tape.title ?? '') === edit.title ? prev : updateTape(prev, id, { title: edit.title })
  }
  if (!Number.isFinite(edit.nx) || !Number.isFinite(edit.ny)) return prev
  const nx = clamp(edit.nx)
  const ny = clamp(edit.ny)
  return nx === tape.nx && ny === tape.ny ? prev : updateTape(prev, id, { nx, ny })
}

/** An absent caption and an empty one are the same value. */
function sameValue(kind: TapeGestureKind, a: Tape | undefined, b: Tape | undefined): boolean {
  if (!a || !b) return a === b
  return kind === 'move' ? a.nx === b.nx && a.ny === b.ny : (a.title ?? '') === (b.title ?? '')
}

export function stepGesture(
  gesture: TapeGesture | null,
  stacks: HistoryStacks,
  prev: Session,
  token: symbol,
  edit: TapeEdit
): HistoryTransition {
  const idle = { session: prev, stacks, gesture }
  if (!gesture || gesture.token !== token || gesture.kind !== edit.kind) return idle
  // Something else changed the session: this gesture no longer owns it.
  if (!isLive(gesture, prev)) return { session: prev, stacks, gesture: null }

  const next = edited(prev, gesture.id, edit)
  if (next === prev) return idle

  const group = gesture.group
  if (!group) {
    return {
      session: next,
      stacks: { past: [...stacks.past.slice(-(HISTORY_LIMIT - 1)), prev], future: [] },
      gesture: { ...gesture, anchor: next, group: { before: prev, after: next, stacks } }
    }
  }
  if (sameValue(gesture.kind, tapeOf(group.before, gesture.id), tapeOf(next, gesture.id))) {
    return {
      session: group.before,
      stacks: group.stacks,
      gesture: { ...gesture, anchor: group.before, group: null }
    }
  }
  return { session: next, stacks, gesture: { ...gesture, group: { ...group, after: next } } }
}

export function finishGesture(
  gesture: TapeGesture | null,
  stacks: HistoryStacks,
  session: Session,
  token: symbol,
  cancel: boolean
): HistoryTransition {
  if (!gesture || gesture.token !== token) return { session, stacks, gesture }
  const group = gesture.group
  if (cancel && group && group.after === session) {
    return { session: group.before, stacks: group.stacks, gesture: null }
  }
  return { session, stacks, gesture: null }
}
