/**
 * Typed tape placement model checks. Synthetic data only.
 *
 * Mirrors how the keypad and App use tape-placement.ts: the keypad plans from a
 * draft, App applies it through placeTapeOnce against the session and the two
 * history stacks it holds.
 */
import assert from 'node:assert/strict'
import {
  addTape, compareTapeToStated, newSession, parseSession, tapeSourceAvailable, toSaved,
  type Session, type Tape, type TapeSource
} from '../src/renderer/src/session'
import { HISTORY_LIMIT, type HistoryStacks } from '../src/renderer/src/tape-history'
import {
  openPlacementDraft, placeTapeOnce, placementDraftIsCurrent, placementPercent, planPlacement,
  type TapePlacementDraft
} from '../src/renderer/src/tape-placement'

const sha = 'a'.repeat(64)
const linked: TapeSource = { page: 'pg_1', rect: [0.1, 0.2, 0.3, 0.4], text: '100.00', sourceIndex: 0, fingerprint: sha } as TapeSource
const source = {
  id: 'src_1', path: '/synthetic/ordinary.pdf', name: 'ordinary.pdf', nPages: 1, kind: 'pdf', outline: [],
  fingerprint: { sha256: sha, size: 100, mtime_ns: 1 }
}

const build = (nx: number, ny: number): { session: Session; id: string; other: string } => {
  const binder = {
    ...newSession(), seq: 1, sources: [source],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0, sourceLabel: '' }]
  } as Session
  const first = addTape(binder, {
    page: 'pg_1', nx, ny, size: 11, title: 'Cash',
    entries: [{ value: 100, op: '+', source: linked, note: 'Deposit' }, { value: 25.5, op: '-' }]
  })
  const second = addTape(first.session, { page: 'pg_1', nx: 0.9, ny: 0.9, entries: [{ value: 1, op: '+' }] })
  return { session: second.session, id: first.id, other: second.id }
}
const tapeOf = (s: Session, id: string): Tape => s.tapes!.find((t) => t.id === id)!
const draftWith = (tape: Tape, x?: string, y?: string): TapePlacementDraft =>
  ({ ...openPlacementDraft(tape), ...(x === undefined ? {} : { x }), ...(y === undefined ? {} : { y }) })
const stacksOf = (past: Session[], future: Session[]): HistoryStacks => ({ past, future })

// -- the field shows a rounded percentage without exponents
assert.equal(placementPercent(0.5), '50')
assert.equal(placementPercent(1), '100')
assert.equal(placementPercent(0), '0')
assert.equal(placementPercent(1 / 3), '33.33')
assert.equal(placementPercent(0.123456), '12.35')
assert.equal(placementPercent(0.000001), '0')
assert.equal(placementPercent(0.07), '7')

// -- leaving an axis untouched keeps the exact stored coordinate (high precision)
{
  const { session, id } = build(1 / 3, 0.123456789)
  const tape = tapeOf(session, id)
  const draft = openPlacementDraft(tape)
  assert.deepEqual([draft.x, draft.y], ['33.33', '12.35'])
  assert.deepEqual(planPlacement(draft, tape), { kind: 'unchanged' }, 'opening and applying changes nothing')
  const plan = planPlacement(draftWith(tape, undefined, '60'), tape)
  assert.deepEqual(plan, { kind: 'move', nx: 1 / 3, ny: 0.6 }, 'the untouched axis is not rounded')
  const placed = placeTapeOnce(stacksOf([], []), session, draft, plan as { nx: number; ny: number })
  assert.equal(placed.outcome, 'moved')
  assert.equal(tapeOf(placed.session, id).nx, 1 / 3)
  assert.equal(tapeOf(placed.session, id).ny, 0.6)
}

// -- changing a high-precision axis and restoring the displayed value is no edit
{
  const { session, id } = build(1 / 3, 0.123456789)
  const tape = tapeOf(session, id)
  for (const restored of ['33.33', ' 33.33 ', '33.330', '33.33%', '033.33', '+33.33']) {
    assert.deepEqual(planPlacement(draftWith(tape, restored), tape), { kind: 'unchanged' },
      `restoring the displayed value as "${restored}" is not a phantom edit`)
  }
  assert.deepEqual(planPlacement(draftWith(tape, '33.33', '12.35'), tape), { kind: 'unchanged' })
  // A different figure is a real edit, even one hundredth away.
  assert.deepEqual(planPlacement(draftWith(tape, '33.34'), tape), { kind: 'move', nx: 33.34 / 100, ny: tape.ny })
  // Clamped values that land back on the stored edge are net-zero too.
  const edge = tapeOf(build(0, 1).session, build(0, 1).id)
  assert.deepEqual(planPlacement(draftWith(edge, '-5', '250'), edge), { kind: 'unchanged' })
}

// -- a net-zero apply preserves the session, both stacks and the redo entry
{
  const { session, id } = build(1 / 3, 0.25)
  const redoEntry = { ...newSession(), seq: 77 } as Session
  const past = [{ ...newSession(), seq: 5 } as Session]
  const future = [redoEntry]
  const stacks = stacksOf(past, future)
  const tape = tapeOf(session, id)
  const same = placeTapeOnce(stacks, session, openPlacementDraft(tape), { nx: tape.nx, ny: tape.ny })
  assert.equal(same.outcome, 'unchanged')
  assert.equal(same.session, session)
  assert.equal(same.stacks, stacks)
  assert.equal(same.stacks.past, past)
  assert.equal(same.stacks.future, future)
  assert.deepEqual(future, [redoEntry])
}

// -- invalid entries name the axis and plan nothing
{
  const { session, id } = build(0.25, 0.4)
  const tape = tapeOf(session, id)
  for (const bad of ['', '  ', 'abc', '1e2', '--5', '5,5', 'Infinity', 'NaN', '12 3', '%', '.']) {
    const plan = planPlacement(draftWith(tape, bad), tape)
    assert.equal(plan.kind, 'invalid', `"${bad}" is invalid`)
    if (plan.kind === 'invalid') assert.equal(plan.axis, 'x')
    const plan2 = planPlacement(draftWith(tape, undefined, bad), tape)
    assert.equal(plan2.kind, 'invalid')
    if (plan2.kind === 'invalid') assert.equal(plan2.axis, 'y')
  }
  // The first bad axis wins, and a valid one never hides it.
  const both = planPlacement(draftWith(tape, '10', 'x'), tape)
  assert.equal(both.kind, 'invalid')
  // Whole numbers, decimals and a trailing percent sign parse.
  assert.deepEqual(planPlacement(draftWith(tape, '10', '.5'), tape), { kind: 'move', nx: 0.1, ny: 0.005 })
  assert.deepEqual(planPlacement(draftWith(tape, '12.5%', '7.'), tape), { kind: 'move', nx: 0.125, ny: 0.07 })
}

// -- out-of-range values are bounded exactly as a drag is
{
  const { session, id } = build(0.25, 0.4)
  const tape = tapeOf(session, id)
  assert.deepEqual(planPlacement(draftWith(tape, '150', '-20'), tape), { kind: 'move', nx: 1, ny: 0 })
  assert.deepEqual(planPlacement(draftWith(tape, '100', '0'), tape), { kind: 'move', nx: 1, ny: 0 })
  assert.deepEqual(planPlacement(draftWith(tape, '1e400'), tape).kind, 'invalid')
  assert.deepEqual(planPlacement(draftWith(tape, '9'.repeat(300)), tape), { kind: 'move', nx: 1, ny: tape.ny })
  assert.equal(planPlacement(draftWith(tape, '9'.repeat(400)), tape).kind, 'invalid', 'a figure beyond range is not a number')
}

// -- both axes are one undoable move; redo is cleared; undo restores the exact session
{
  const { session, id } = build(1 / 3, 0.4)
  const earlier = { ...newSession(), seq: 3 } as Session
  const redoEntry = { ...newSession(), seq: 99 } as Session
  const past = [earlier]
  const future = [redoEntry]
  const tape = tapeOf(session, id)
  const draft = draftWith(tape, '70', '20')
  const plan = planPlacement(draft, tape)
  assert.deepEqual(plan, { kind: 'move', nx: 0.7, ny: 0.2 })
  const placed = placeTapeOnce(stacksOf(past, future), session, draft, plan as { nx: number; ny: number })
  assert.equal(placed.outcome, 'moved')
  assert.equal(tapeOf(placed.session, id).nx, 0.7)
  assert.equal(tapeOf(placed.session, id).ny, 0.2)
  assert.equal(placed.stacks.past.length, 2, 'one step for two axes')
  assert.equal(placed.stacks.past.at(-1), session, 'the step holds the exact prior session')
  assert.equal(placed.stacks.future.length, 0, 'a real move clears redo')
  assert.deepEqual(past, [earlier], 'the caller\'s stacks are not mutated')
  assert.deepEqual(future, [redoEntry])
  // Undo as App does it.
  const undone = placed.stacks.past.at(-1)!
  assert.equal(tapeOf(undone, id).nx, 1 / 3, 'undo returns the unrounded coordinate')
  assert.equal(tapeOf(undone, id).ny, 0.4)

  // At the history limit the oldest step is dropped like every other commit.
  const full = Array.from({ length: HISTORY_LIMIT }, (_, i) => ({ ...newSession(), seq: i }) as Session)
  const capped = placeTapeOnce(stacksOf(full, []), session, draft, { nx: 0.7, ny: 0.2 })
  assert.equal(capped.stacks.past.length, HISTORY_LIMIT)
  assert.equal(capped.stacks.past.at(-1), session)
}

// -- a stale draft is refused: selection or placement changed
{
  const { session, id, other } = build(0.25, 0.4)
  const tape = tapeOf(session, id)
  const draft = draftWith(tape, '60', '60')
  const redoEntry = { ...newSession(), seq: 42 } as Session
  const stacks = stacksOf([], [redoEntry])

  assert.equal(placementDraftIsCurrent(draft, tape), true)
  assert.equal(placementDraftIsCurrent(draft, tapeOf(session, other)), false, 'another tape is not this draft')
  assert.equal(placementDraftIsCurrent(draft, undefined), false)
  assert.deepEqual(planPlacement(draft, tapeOf(session, other)), { kind: 'stale' })
  assert.deepEqual(planPlacement(draft, undefined), { kind: 'stale' })

  // The tape was dragged (or undone, or moved by an agent) after the draft opened.
  const moved = placeTapeOnce(stacksOf([], []), session, openPlacementDraft(tape), { nx: 0.5, ny: 0.4 })
  assert.equal(moved.outcome, 'moved')
  const dragged = moved.session
  assert.equal(placementDraftIsCurrent(draft, tapeOf(dragged, id)), false)
  assert.deepEqual(planPlacement(draft, tapeOf(dragged, id)), { kind: 'stale' })
  const refused = placeTapeOnce(stacks, dragged, draft, { nx: 0.6, ny: 0.6 })
  assert.equal(refused.outcome, 'stale')
  assert.equal(refused.session, dragged)
  assert.equal(refused.stacks, stacks)
  assert.deepEqual(stacks.future, [redoEntry])

  // The tape is gone.
  const gone = { ...session, tapes: session.tapes!.filter((t) => t.id !== id) }
  const missing = placeTapeOnce(stacks, gone, draft, { nx: 0.6, ny: 0.6 })
  assert.equal(missing.outcome, 'stale')
  assert.equal(missing.session, gone)

  // A move that lands on the very spot the draft started from is current again.
  const back = placeTapeOnce(stacksOf([], []), dragged, { tapeId: id, nx: 0.5, ny: 0.4 }, { nx: 0.25, ny: 0.4 })
  assert.equal(placementDraftIsCurrent(draft, tapeOf(back.session, id)), true)
}

// -- only the tape's own coordinates change: entries, evidence, footing, exceptions
{
  const built = build(1 / 3, 0.4)
  const checked = compareTapeToStated(built.session, built.id, '80.00')
  assert.ok('session' in checked, 'the tape is footed and does not foot')
  const session = checked.session
  const before = tapeOf(session, built.id)
  assert.ok(before.footing && session.footingExceptions?.length === 1)
  assert.equal(tapeSourceAvailable(session, linked), true)

  const draft = draftWith(before, '5', '95')
  const plan = planPlacement(draft, before) as { kind: 'move'; nx: number; ny: number }
  const placed = placeTapeOnce(stacksOf([], []), session, draft, plan)
  assert.equal(placed.outcome, 'moved', 'a footed tape can be repositioned')
  const after = tapeOf(placed.session, built.id)
  assert.deepEqual({ ...after, nx: 0, ny: 0 }, { ...before, nx: 0, ny: 0 }, 'nothing but the center changed')
  assert.equal(after.entries, before.entries, 'entries are carried over as they were')
  assert.equal(after.entries[0].source, linked, 'the linked evidence rectangle is untouched')
  assert.deepEqual(after.entries[0].source!.rect, [0.1, 0.2, 0.3, 0.4])
  assert.equal(after.footing, before.footing)
  assert.equal(placed.session.footingExceptions, session.footingExceptions)
  assert.equal(tapeOf(placed.session, built.other), tapeOf(session, built.other), 'other tapes are the same objects')
  assert.equal(placed.session.pages, session.pages)
  assert.equal(placed.session.sources, session.sources)

  // Save and reopen.
  const reopened = parseSession(JSON.parse(JSON.stringify(toSaved(placed.session))))
  assert.ok('session' in reopened)
  const again = tapeOf(reopened.session, built.id)
  assert.equal(again.nx, 0.05)
  assert.equal(again.ny, 0.95)
  assert.deepEqual(again.entries, before.entries)
  assert.deepEqual(again.footing, before.footing)
  assert.deepEqual(reopened.session.footingExceptions, session.footingExceptions)
  assert.equal(tapeSourceAvailable(reopened.session, again.entries[0].source!), true)

  // A reopened high-precision tape still reads as untouched.
  const precise = build(1 / 3, 0.123456789)
  const savedPrecise = parseSession(JSON.parse(JSON.stringify(toSaved(precise.session))))
  assert.ok('session' in savedPrecise)
  const preciseTape = tapeOf(savedPrecise.session, precise.id)
  assert.equal(preciseTape.nx, 1 / 3)
  assert.equal(preciseTape.ny, 0.123456789)
  assert.deepEqual(planPlacement(draftWith(preciseTape, '33.33'), preciseTape), { kind: 'unchanged' })
}

console.log('tape placement: passed')
