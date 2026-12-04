/**
 * Tape caption and drag history. Synthetic data only.
 *
 * `Harness` mirrors how App wires tape-history.ts to its two stacks, its
 * undo/redo and its other commits, so the grouping rules are exercised the way
 * the app uses them. The pointer tracker is driven through a fake window.
 */
import assert from 'node:assert/strict'
import { addTape, newSession, updateTape, type Session, type TapeSource } from '../src/renderer/src/session'
import { recordFootingException } from '../src/renderer/src/footing-exceptions'
import {
  HISTORY_LIMIT, beginGesture, finishGesture, isLive, stepGesture,
  type HistoryStacks, type HistoryTransition, type TapeGesture
} from '../src/renderer/src/tape-history'
import { trackTapeDrag, type DragHost, type PointerLike } from '../src/renderer/src/tape-drag'

class Harness {
  session: Session
  past: Session[] = []
  future: Session[] = []
  gesture: TapeGesture | null = null
  constructor(session: Session) { this.session = session }

  private run(step: (g: TapeGesture | null, s: HistoryStacks, cur: Session) => HistoryTransition): void {
    const r = step(this.gesture, { past: this.past, future: this.future }, this.session)
    this.gesture = r.gesture
    this.past = r.stacks.past
    this.future = r.stacks.future
    this.session = r.session
  }
  /** App.apply: any other committed edit. */
  apply(next: Session): void {
    this.gesture = null
    this.past = [...this.past.slice(-49), this.session]
    this.future = []
    this.session = next
  }
  undo(): void {
    const prev = this.past.pop()
    if (!prev) return
    this.gesture = null
    this.future = [...this.future, this.session]
    this.session = prev
  }
  redo(): void {
    const next = this.future.pop()
    if (!next) return
    this.gesture = null
    this.past = [...this.past, this.session]
    this.session = next
  }
  beginMove(id: string): symbol {
    const token = Symbol('move')
    this.run((_g, s, cur) => ({ session: cur, stacks: s, gesture: beginGesture(token, 'move', id, cur) }))
    return token
  }
  move(token: symbol, nx: number, ny: number): void {
    this.run((g, s, cur) => stepGesture(g, s, cur, token, { kind: 'move', nx, ny }))
  }
  endMove(token: symbol, cancel: boolean): void {
    this.run((g, s, cur) => finishGesture(g, s, cur, token, cancel))
  }
  focusTitle(id: string): void {
    this.run((_g, s, cur) => ({ session: cur, stacks: s, gesture: beginGesture(Symbol('title'), 'title', id, cur) }))
  }
  title(id: string, title: string): void {
    this.run((g, s, cur) => {
      const open = g?.kind === 'title' && g.id === id && isLive(g, cur) ? g : beginGesture(Symbol('title'), 'title', id, cur)
      return stepGesture(open, s, cur, open.token, { kind: 'title', title })
    })
  }
  blurTitle(id: string): void {
    this.run((g, s, cur) => g?.kind === 'title' && g.id === id
      ? finishGesture(g, s, cur, g.token, false) : { session: cur, stacks: s, gesture: g })
  }
}

const base = (title?: string): { session: Session; id: string } => {
  const source = { id: 'src_1', path: '/synthetic/ordinary.pdf', name: 'ordinary.pdf', nPages: 1, kind: 'pdf', outline: [] }
  const binder = {
    ...newSession(), seq: 1, sources: [source],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0, sourceLabel: '' }]
  } as Session
  return addTape(binder, {
    page: 'pg_1', nx: 0.25, ny: 0.4, entries: [{ value: 100, op: '+' }, { value: 25.5, op: '-' }],
    ...(title === undefined ? {} : { title })
  })
}
const tapeOf = (s: Session, id: string) => s.tapes!.find((t) => t.id === id)!
const mark = (name: string): Session => ({ ...newSession(), seq: 0, reviewer: name })

// -- one focused caption edit is one live undo step
{
  const { session, id } = base('Cash')
  const h = new Harness(session)
  h.focusTitle(id)
  h.title(id, 'Cash a'); assert.equal(tapeOf(h.session, id).title, 'Cash a', 'live while typing')
  h.title(id, 'Cash ab'); h.title(id, 'Cash abc')
  h.blurTitle(id)
  assert.equal(h.past.length, 1)
  h.undo(); assert.equal(h.session, session); assert.equal(h.future.length, 1)
  h.redo(); assert.equal(tapeOf(h.session, id).title, 'Cash abc')
  h.focusTitle(id); h.title(id, 'Cash abcd'); h.blurTitle(id)
  assert.equal(h.past.length, 2, 'a second focus is a second step')
}

// -- an unchanged value, a bare focus and a tap add nothing
{
  const { session, id } = base('Cash')
  const h = new Harness(session)
  h.focusTitle(id); h.title(id, 'Cash'); h.blurTitle(id)
  assert.equal(h.past.length, 0); assert.equal(h.session, session)
  const token = h.beginMove(id); h.move(token, 0.25, 0.4); h.endMove(token, false)
  assert.equal(h.past.length, 0); assert.equal(h.session, session)
  const absent = base()
  const g = new Harness(absent.session)
  g.focusTitle(absent.id); g.title(absent.id, ''); g.blurTitle(absent.id)
  assert.equal(g.past.length, 0); assert.equal(g.session, absent.session, 'empty over absent is unchanged')
}

// -- absent caption: type, clear during the same focus is net zero, record shape intact
{
  const { session, id } = base()
  assert.ok(!('title' in tapeOf(session, id)))
  const earlier = mark('earlier')
  const h = new Harness(session)
  h.past = [earlier]; const future = [mark('redo-a'), mark('redo-b')]; h.future = future.slice()
  h.focusTitle(id)
  h.title(id, 'x'); assert.equal(tapeOf(h.session, id).title, 'x')
  assert.equal(h.past.length, 2)
  h.title(id, '')
  assert.equal(h.session, session, 'the original session object is back')
  assert.ok(!('title' in tapeOf(h.session, id)), 'no empty title key left behind')
  assert.deepEqual(h.past, [earlier]); assert.deepEqual(h.future, future)
  h.blurTitle(id)
  assert.deepEqual(h.past, [earlier]); assert.deepEqual(h.future, future)
  // Typing again in the same focus after returning to net zero still groups to one step.
  const k = new Harness(session)
  k.focusTitle(id); k.title(id, 'a'); k.title(id, ''); k.title(id, 'b'); k.title(id, 'bc'); k.blurTitle(id)
  assert.equal(k.past.length, 1); assert.equal(tapeOf(k.session, id).title, 'bc')
}

// -- net-zero and cancelled gestures keep even the oldest undo at the limit
{
  const { session, id } = base('Cash')
  const oldest = mark('oldest')
  const history = [oldest, ...Array.from({ length: HISTORY_LIMIT - 1 }, (_, i) => mark(`h${i}`))]
  assert.equal(history.length, HISTORY_LIMIT)
  const h = new Harness(session)
  h.past = history.slice()
  h.focusTitle(id); h.title(id, 'Cash!')
  assert.equal(h.past.length, HISTORY_LIMIT); assert.ok(!h.past.includes(oldest), 'oldest is shifted while a step is open')
  h.title(id, 'Cash')
  assert.deepEqual(h.past, history); assert.equal(h.past[0], oldest)
  const token = h.beginMove(id)
  h.move(token, 0.9, 0.9); h.move(token, 0.25, 0.4)
  assert.deepEqual(h.past, history, 'drag back to the start is net zero')
  h.move(token, 0.8, 0.1); h.endMove(token, true)
  assert.deepEqual(h.past, history); assert.equal(h.session, session)
  assert.deepEqual([tapeOf(h.session, id).nx, tapeOf(h.session, id).ny], [0.25, 0.4])
}

// -- drag is one step; undo/redo restore exact positions
{
  const { session, id } = base('Cash')
  const h = new Harness(session)
  const token = h.beginMove(id)
  h.move(token, 0.4, 0.5); h.move(token, 0.6, 0.7); h.move(token, 2, -1)
  assert.deepEqual([tapeOf(h.session, id).nx, tapeOf(h.session, id).ny], [1, 0], 'clamped and live')
  h.endMove(token, false)
  assert.equal(h.past.length, 1)
  const dragged = h.session
  h.undo(); assert.equal(h.session, session)
  h.redo(); assert.equal(h.session, dragged)
}

// -- undo a drag, start a new one, cancel it: later moves do nothing, redo is exact
{
  const { session, id } = base('Cash')
  const h = new Harness(session)
  const first = h.beginMove(id); h.move(first, 0.7, 0.6); h.endMove(first, false)
  const saved = h.session
  h.undo()
  assert.equal(h.future.length, 1)
  const second = h.beginMove(id); h.move(second, 0.5, 0.5)
  assert.equal(h.future.length, 0, 'redo is dropped while the new drag is open')
  h.endMove(second, true)
  assert.equal(h.session, session); assert.equal(h.future.length, 1)
  h.move(second, 0.9, 0.9)
  assert.equal(h.session, session, 'movement after cancellation does nothing')
  assert.equal(h.past.length, 0)
  h.redo()
  assert.equal(h.session, saved)
  assert.deepEqual([tapeOf(h.session, id).nx, tapeOf(h.session, id).ny], [0.7, 0.6])
}

// -- a distinct gesture, another edit, or undo/redo closes the group
{
  const { session, id } = base('Cash')
  // Distinct drag.
  let h = new Harness(session)
  const a = h.beginMove(id); h.move(a, 0.5, 0.5)
  const b = h.beginMove(id); h.move(a, 0.6, 0.6); h.move(b, 0.7, 0.7); h.endMove(b, false)
  assert.equal(h.past.length, 2, 'two drags are two steps; the superseded one is dead')
  assert.deepEqual([tapeOf(h.session, id).nx, tapeOf(h.session, id).ny], [0.7, 0.7])
  // Intervening edit.
  h = new Harness(session)
  const c = h.beginMove(id); h.move(c, 0.5, 0.5)
  h.apply({ ...h.session, reviewer: 'AB' })
  h.move(c, 0.6, 0.6)
  assert.equal(tapeOf(h.session, id).nx, 0.5, 'a dead drag no longer moves the tape')
  assert.equal(h.session.reviewer, 'AB'); assert.equal(h.past.length, 2)
  // An edit made outside the history paths (identity change) also ends ownership.
  h = new Harness(session)
  const d = h.beginMove(id); h.move(d, 0.5, 0.5)
  h.session = { ...h.session, reviewer: 'CD' }
  h.move(d, 0.6, 0.6); h.endMove(d, true)
  assert.equal(h.session.reviewer, 'CD', 'unrelated edit survives a cancel'); assert.equal(tapeOf(h.session, id).nx, 0.5)
  // Undo then redo hands back the identical session object; typing must start a new step.
  h = new Harness(session)
  h.focusTitle(id); h.title(id, 'one')
  const after = h.session
  h.undo(); h.redo()
  assert.equal(h.session, after, 'redo restores the identical object')
  h.title(id, 'one two'); h.blurTitle(id)
  assert.equal(h.past.length, 2, 'typing after redo is its own step')
  h.undo(); assert.equal(tapeOf(h.session, id).title, 'one')
  // Typing after undo in the same focus is a new step too.
  h = new Harness(session)
  h.focusTitle(id); h.title(id, 'one'); h.undo(); h.title(id, 'two'); h.blurTitle(id)
  assert.equal(tapeOf(h.session, id).title, 'two'); assert.equal(h.past.length, 1); assert.equal(h.future.length, 0)
  // A moved tape whose redo restores the identical object closes a drag too.
  h = new Harness(session)
  const e = h.beginMove(id); h.move(e, 0.5, 0.5)
  h.undo(); h.redo()
  h.move(e, 0.9, 0.9)
  assert.equal(tapeOf(h.session, id).nx, 0.5)
  assert.equal(h.past.length, 1)
}

// -- values, figure links and footing exceptions are untouched
{
  const { session: plain, id } = base('Cash')
  const figure = { page: 'pg_1', text: '100.00', rect: [0.1, 0.1, 0.2, 0.2] } as unknown as TapeSource
  const withLink = updateTape(plain, id, {
    entries: [{ value: 100, op: '+', source: figure }, { value: 25.5, op: '-' }],
    footing: { expectedCents: 7000, toleranceCents: 0 }
  })
  const linked = { session: recordFootingException(withLink, { page: 'pg_1', detail: 'Tape is $5.50 off', tapeId: id }).session }
  const h = new Harness(linked.session)
  const before = tapeOf(h.session, id)
  const token = h.beginMove(id); h.move(token, 0.9, 0.2); h.endMove(token, false)
  h.focusTitle(id); h.title(id, 'Cash, footed'); h.blurTitle(id)
  const after = tapeOf(h.session, id)
  assert.deepEqual(after.entries, before.entries)
  assert.equal(after.entries[0].source, figure, 'the figure link is the same object')
  assert.equal(after.footing, before.footing)
  assert.equal(h.session.footingExceptions, linked.session.footingExceptions)
  assert.equal(h.session.footingExceptions?.length, 1)
  assert.equal(h.past.length, 2)
  h.undo(); h.undo()
  assert.equal(h.session, linked.session)
}

// -- pointer tracking
{
  type Listener = (event: PointerLike) => void
  const listeners = new Map<string, Set<Listener>>()
  const host: DragHost = {
    addEventListener: (type, l) => { (listeners.get(type) ?? listeners.set(type, new Set()).get(type)!).add(l) },
    removeEventListener: (type, l) => { listeners.get(type)?.delete(l) }
  }
  const fire = (type: string, pointerId: number, x = 0, y = 0): void =>
    [...(listeners.get(type) ?? [])].forEach((l) => l({ pointerId, clientX: x, clientY: y }))
  const count = (): number => [...listeners.values()].reduce((n, set) => n + set.size, 0)
  const run = (): { log: string[]; stop: () => void; settled: () => number } => {
    const log: string[] = []
    let settled = 0
    const stop = trackTapeDrag<number>(host, { pointerId: 7, clientX: 10, clientY: 10 }, {
      begin: () => { log.push('begin'); return 1 },
      move: (_g, e) => log.push(`move ${e.clientX},${e.clientY}`),
      end: (_g, cancel) => log.push(cancel ? 'cancel' : 'end'),
      tap: () => log.push('tap'),
      settled: () => { settled += 1 }
    })
    return { log, stop, settled: () => settled }
  }

  let t = run()
  assert.equal(count(), 3)
  fire('pointermove', 8, 90, 90); fire('pointerup', 8)
  assert.deepEqual(t.log, [], 'another pointer is ignored')
  fire('pointermove', 7, 11, 11); fire('pointerup', 7)
  assert.deepEqual(t.log, ['tap'], 'a press that never travels is a tap'); assert.equal(count(), 0)

  t = run(); fire('pointermove', 7, 20, 10); fire('pointermove', 7, 21, 10); fire('pointermove', 9, 50, 50); fire('pointerup', 9)
  assert.deepEqual(t.log, ['begin', 'move 20,10', 'move 21,10']); assert.equal(count(), 3)
  fire('pointerup', 7)
  assert.deepEqual(t.log.slice(-1), ['end']); assert.equal(count(), 0); assert.equal(t.settled(), 1)
  fire('pointermove', 7, 99, 99)
  assert.equal(t.log.length, 4, 'nothing after release')

  t = run(); fire('pointermove', 7, 30, 10); fire('pointercancel', 6); fire('pointercancel', 7)
  assert.deepEqual(t.log, ['begin', 'move 30,10', 'cancel']); assert.equal(count(), 0)
  fire('pointermove', 7, 40, 40); fire('pointerup', 7)
  assert.equal(t.log.length, 3, 'nothing after cancellation')

  t = run(); fire('pointercancel', 7)
  assert.deepEqual(t.log, [], 'a cancelled tap is not a tap'); assert.equal(count(), 0)

  t = run(); fire('pointermove', 7, 30, 10); t.stop()
  assert.deepEqual(t.log, ['begin', 'move 30,10', 'end']); assert.equal(count(), 0)
  t.stop(); fire('pointerup', 7)
  assert.equal(t.log.length, 3); assert.equal(t.settled(), 1, 'disposal is idempotent')
  t = run(); t.stop(); assert.deepEqual(t.log, []); assert.equal(count(), 0)
}

console.log('tape history: caption and drag grouping, net-zero restore, cancellation, pointer lifecycle passed')
