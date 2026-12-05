/**
 * Insert-before-row checks: model, evidence, stale targets, locked tapes, history.
 * Synthetic data only.
 */
import assert from 'node:assert/strict'
import {
  addTape, compareTapeToStated, newSession, tapeRunningCents, updateTapeEntry,
  type Session, type Tape, type TapeEntry, type TapeSource
} from '../src/renderer/src/session'
import type { HistoryStacks } from '../src/renderer/src/tape-history'
import {
  commitTapeInsert, insertBlockReason, planTapeInsert, type TapeInsertLive, type TapeInsertPreview
} from '../src/renderer/src/tape-insert'

function check(name: string, body: () => void): void {
  try {
    body()
  } catch (error) {
    console.error(`FAILED: ${name}`)
    throw error
  }
}

const sha = 'a'.repeat(64)
const linked: TapeSource = { page: 'pg_1', rect: [0.1, 0.2, 0.3, 0.4], text: '50.00', sourceIndex: 0, fingerprint: sha }
const source = {
  id: 'src_1', path: '/synthetic/ordinary.pdf', name: 'ordinary.pdf', nPages: 1, kind: 'pdf', outline: [],
  fingerprint: { sha256: sha, size: 100, mtime_ns: 1 }
}
// Duplicate 50.00 rows at 1 and 2, mixed operators, evidence on rows 1 and 3.
const entries: TapeEntry[] = [
  { value: 100, op: '+', note: 'Deposit' },
  { value: 50, op: '+', source: linked, note: 'First fifty' },
  { value: 50, op: '+' },
  { value: 1.5, op: '×', addedBy: 'agent' },
  { value: 20.25, op: '-', note: 'Fee' }
]

function build(): { session: Session; main: string; footed: string } {
  const binder = {
    ...newSession(), seq: 1, sources: [source],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0, sourceLabel: '' }]
  } as Session
  const first = addTape(binder, { page: 'pg_1', nx: 0.3, ny: 0.3, entries })
  const second = addTape(first.session, { page: 'pg_1', nx: 0.7, ny: 0.7, entries: [{ value: 100, op: '+' }, { value: 150, op: '+' }] })
  const checked = compareTapeToStated(second.session, second.id, '500.00')
  if (!('session' in checked)) throw new Error('fixture could not foot')
  return { session: checked.session, main: first.id, footed: second.id }
}

const tapeOf = (session: Session, id: string): Tape => {
  const tape = session.tapes?.find((item) => item.id === id)
  if (!tape) throw new Error(`missing tape ${id}`)
  return tape
}

const REV = 7
/** The live binder as the app sees it: a revision and the session rendered at it. */
const liveOf = (session: Session, revision = REV): TapeInsertLive => ({ revision, session })

function previewOf(tape: Tape, index: number, text: string, revision = REV): TapeInsertPreview {
  const plan = planTapeInsert(tape, index, text, revision)
  if (!plan.ok) throw new Error(plan.message)
  return plan.preview
}

check('insert goes before the chosen duplicate row, keeps order and neighbours byte-equivalent', () => {
  const built = build()
  const before = tapeOf(built.session, built.main)
  const preview = previewOf(before, 2, '10.00')
  const earlier = { ...newSession(), seq: 5 } as Session
  const redo = { ...newSession(), seq: 77 } as Session
  const stacks: HistoryStacks = { past: [earlier], future: [redo] }
  const done = commitTapeInsert(stacks, built.session, preview, liveOf(built.session))
  assert.equal(done.outcome, 'inserted')
  const after = tapeOf(done.session, built.main)
  assert.equal(after.entries.length, 6)
  assert.deepEqual(after.entries[2], { value: 10, op: '+' }, 'plain manual row, no note, source or attribution')
  for (const [from, to] of [[0, 0], [1, 1], [2, 3], [3, 4], [4, 5]]) {
    assert.equal(after.entries[to], before.entries[from], `row ${from} is the same object`)
    assert.equal(JSON.stringify(after.entries[to]), JSON.stringify(before.entries[from]))
  }
  assert.equal(after.entries[1].source, linked)
  // 100 + 50 + 10 + 50 = 210, x1.5 = 315, - 20.25 = 294.75
  assert.deepEqual(tapeRunningCents(after.entries), [10000, 15000, 16000, 21000, 31500, 29475])
  assert.equal(preview.totalText, '294.75')
  assert.equal(done.stacks.past.length, 2)
  assert.equal(done.stacks.past[1], built.session, 'one undo step holds the prior session')
  assert.deepEqual(done.stacks.future, [])
  assert.equal(tapeOf(done.session, built.footed), tapeOf(built.session, built.footed))
  assert.equal(done.session.footingExceptions, built.session.footingExceptions, 'open finding retained')
  assert.equal(done.session.footingExceptions?.length, 1)
  assert.deepEqual(stacks.past, [earlier])

  const first = commitTapeInsert(stacks, built.session, previewOf(before, 0, '-5.00'), liveOf(built.session))
  const head = tapeOf(first.session, built.main).entries
  assert.deepEqual(head[0], { value: 5, op: '-' }, 'a negative amount becomes a subtract row')
  assert.equal(head[1], before.entries[0])
})

check('empty, invalid and multi-line input never become zero', () => {
  const tape = tapeOf(build().session, build().main)
  for (const text of ['', '   ', 'abc', '1.234', '1\n2', '=1+1', '1 2']) {
    const plan = planTapeInsert(tape, 1, text, REV)
    assert.equal(plan.ok, false, JSON.stringify(text))
  }
  assert.equal(planTapeInsert(tape, 1, '0', REV).ok, true, 'an explicit zero is a typed amount')
  assert.equal(planTapeInsert(tape, -1, '1', REV).ok, false)
  assert.equal(planTapeInsert(tape, tape.entries.length, '1', REV).ok, false)
})

check('stale targets are refused unchanged, including duplicate amounts', () => {
  const built = build()
  const tape = tapeOf(built.session, built.main)
  const preview = previewOf(tape, 2, '10.00')
  const stacks: HistoryStacks = { past: [], future: [{ ...newSession(), seq: 9 } as Session] }
  const refused = (session: Session): string => {
    const result = commitTapeInsert(stacks, session, preview, liveOf(session))
    assert.equal(result.session, session)
    assert.equal(result.stacks, stacks)
    return result.outcome
  }
  assert.equal(refused(updateTapeEntry(built.session, built.main, 1, { value: 60 })), 'stale', 'edited row')
  assert.equal(refused({ ...built.session, tapes: built.session.tapes?.filter((t) => t.id !== built.main) }), 'stale')
  const shifted = { ...built.session, tapes: built.session.tapes?.map((t) =>
    t.id === built.main ? { ...t, entries: t.entries.slice(1) } : t) } as Session
  assert.equal(refused(shifted), 'stale', 'a deleted row shifts the index')
  const note = updateTapeEntry(built.session, built.main, 0, { note: 'Reviewed' })
  assert.equal(commitTapeInsert(stacks, note, preview, liveOf(note)).outcome, 'inserted',
    'a note edit is not a figure change when the live revision is the draft revision')
  const once = commitTapeInsert(stacks, built.session, preview, liveOf(built.session)).session
  const again = commitTapeInsert(stacks, once, preview, liveOf(once))
  assert.equal(again.outcome, 'stale', 'a repeat does not insert twice')
})

check('equal-valued rows with distinct evidence swapped before confirmation: no insert, no history change', () => {
  const sha2 = 'b'.repeat(64)
  const evidenceA: TapeSource = { page: 'pg_1', rect: [0.1, 0.1, 0.2, 0.2], text: '50.00', sourceIndex: 0, fingerprint: sha }
  const evidenceB: TapeSource = { page: 'pg_1', rect: [0.5, 0.5, 0.6, 0.6], text: '50.00', sourceIndex: 0, fingerprint: sha2 }
  const rowA: TapeEntry = { value: 50, op: '+', source: evidenceA, note: 'A' }
  const rowB: TapeEntry = { value: 50, op: '+', source: evidenceB, note: 'B' }
  const built = build()
  const withRows = (rows: TapeEntry[]): Session => ({ ...built.session, tapes: built.session.tapes?.map((t) =>
    t.id === built.main ? { ...t, entries: rows } : t) } as Session)
  const opened = withRows([{ value: 100, op: '+' }, rowA, rowB])
  const swapped = withRows([{ value: 100, op: '+' }, rowB, rowA])
  assert.equal(tapeOf(opened, built.main).entries[1].value, tapeOf(swapped, built.main).entries[1].value)
  const preview = previewOf(tapeOf(opened, built.main), 2, '10.00')
  const earlier = { ...newSession(), seq: 3 } as Session
  const redo = { ...newSession(), seq: 4 } as Session
  const stacks: HistoryStacks = { past: [earlier], future: [redo] }

  // The swap has been rendered as a new live revision.
  const rendered = commitTapeInsert(stacks, swapped, preview, liveOf(swapped, REV + 1))
  assert.equal(rendered.outcome, 'stale')
  assert.equal(rendered.session, swapped, 'no insertion')
  assert.equal(rendered.stacks, stacks, 'no undo or redo mutation')
  assert.deepEqual(stacks.past, [earlier])
  assert.deepEqual(stacks.future, [redo])
  const kept = tapeOf(rendered.session, built.main).entries
  assert.equal(kept.length, 3)
  assert.equal(kept[1], rowB)
  assert.equal(kept[2], rowA)
  assert.equal(kept[1].source, evidenceB, 'linked evidence conserved')
  assert.equal(kept[2].source, evidenceA, 'linked evidence conserved')
  assert.equal(rendered.session.footingExceptions, swapped.footingExceptions, 'footing exception conserved')
  assert.equal(rendered.session.footingExceptions?.length, 1)

  // The updater sees the swapped session before React renders the new revision:
  // the live revision is still the draft's, but the live session is the older one.
  const pending = commitTapeInsert(stacks, swapped, preview, liveOf(opened, REV))
  assert.equal(pending.outcome, 'stale')
  assert.equal(pending.session, swapped)
  assert.equal(pending.stacks, stacks)
})

check('same-value replacement is a new live revision and is refused; unchanged confirmation inserts', () => {
  const built = build()
  const tape = tapeOf(built.session, built.main)
  const preview = previewOf(tape, 2, '10.00')
  const stacks: HistoryStacks = { past: [], future: [] }
  // Same figures, fresh row objects (for example an agent re-pushing the binder).
  const replaced = { ...built.session, tapes: built.session.tapes?.map((t) =>
    t.id === built.main ? { ...t, entries: t.entries.map((e) => ({ ...e })) } : t) } as Session
  assert.equal(commitTapeInsert(stacks, replaced, preview, liveOf(replaced, REV + 1)).outcome, 'stale')
  const refused = commitTapeInsert(stacks, replaced, preview, liveOf(replaced, REV + 1))
  assert.equal(refused.session, replaced)
  assert.equal(refused.stacks, stacks)
  assert.equal(commitTapeInsert(stacks, replaced, preview, liveOf(built.session, REV)).outcome, 'stale',
    'a pending session that is not the rendered one is refused even at the draft revision')
  const ok = commitTapeInsert(stacks, built.session, preview, liveOf(built.session, REV))
  assert.equal(ok.outcome, 'inserted')
  assert.equal(tapeOf(ok.session, built.main).entries.length, tape.entries.length + 1)
  assert.equal(ok.stacks.past.length, 1)
})

check('footed tapes refuse and keep the finding', () => {
  const built = build()
  const checked = compareTapeToStated(built.session, built.main, '300.00')
  if (!('session' in checked)) throw new Error('fixture could not foot')
  const preview = previewOf(tapeOf(built.session, built.main), 1, '5.00')
  const stacks: HistoryStacks = { past: [], future: [] }
  const result = commitTapeInsert(stacks, checked.session, preview, liveOf(checked.session))
  assert.equal(result.outcome, 'locked')
  assert.equal(result.session, checked.session)
  assert.equal(result.stacks, stacks)
  const locked = tapeOf(checked.session, built.main)
  assert.equal(planTapeInsert(locked, 1, '5.00', REV).ok, false)
  assert.notEqual(insertBlockReason(locked, 1), null)
  assert.equal(insertBlockReason(tapeOf(built.session, built.main), 1), null)
  assert.equal(result.session.footingExceptions, checked.session.footingExceptions, 'open finding retained')
})

console.log('tape insert: passed')
