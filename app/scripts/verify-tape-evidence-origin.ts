import assert from 'node:assert/strict'
import { evidenceOriginCurrent, pickOriginControl, resolveOriginFocus, type TapeEvidenceOrigin } from '../src/renderer/src/tape-evidence-origin'
import type { Tape, TapeEntry } from '../src/renderer/src/session'

const source = { page: 'p1', rect: [0.1, 0.1, 0.2, 0.2], text: '10.00' } as unknown as NonNullable<TapeEntry['source']>
const entries = Array.from({ length: 7 }, () => ({ value: 1000, op: '+', source }) as unknown as TapeEntry)
const tape = { id: 't2', entries } as unknown as Tape
const origin: TapeEvidenceOrigin = { tapeId: 't2', index: 6, entry: entries[6], surface: 'row' }

assert.equal(evidenceOriginCurrent(tape, origin), true)
// Duplicate evidence on another line is not the origin.
assert.equal(evidenceOriginCurrent({ ...tape, entries: entries.slice(0, 6) } as Tape, origin), false)
// Changing only the neighbor leaves the origin line valid.
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 5), { ...entries[5], value: 2000 }, entries[6]] } as Tape, origin), true)
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 5), { ...entries[6] }, entries[6]] } as Tape, origin), true)
// Replacing the originating line (even with an equal copy) invalidates it.
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 6), { ...entries[6] }] } as Tape, origin), false)
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 6), { ...entries[6], value: 2000 }] } as Tape, origin), false)
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 6), { ...entries[6], source: undefined }] } as Tape, origin), false)
assert.equal(evidenceOriginCurrent({ ...tape, id: 't3' } as Tape, origin), false)
assert.equal(evidenceOriginCurrent(undefined, origin), false)
assert.equal(evidenceOriginCurrent(tape, null), false)

const control = (line: number, surface: string, shown: boolean, tapeId = 't2') =>
  ({ dataset: { originTape: tapeId, originLine: String(line), originSurface: surface }, getClientRects: () => ({ length: shown ? 1 : 0 }) })
const row6 = control(6, 'row', true)
assert.equal(pickOriginControl([control(5, 'row', true), control(6, 'card', true), row6], origin), row6)
assert.equal(pickOriginControl([control(6, 'row', false), control(5, 'row', true)], origin), null)
assert.equal(pickOriginControl([control(6, 'row', true, 't1')], origin), null)
const review = control(6, 'review', true)
assert.equal(pickOriginControl([control(6, 'row', false), review], origin), review)

// Deferred Back: adjacent equal-valued lines swap distinct printed source
// locations after Back and before focus. The latest session is read at focus.
const srcA = { page: 'p1', rect: [0.1, 0.1, 0.2, 0.2], text: '10.00' } as unknown as NonNullable<TapeEntry['source']>
const srcB = { page: 'p2', rect: [0.5, 0.5, 0.6, 0.6], text: '10.00' } as unknown as NonNullable<TapeEntry['source']>
const lineA = { value: 1000, op: '+', source: srcA } as unknown as TapeEntry
const lineB = { value: 1000, op: '+', source: srcB } as unknown as TapeEntry
const deferredOrigin: TapeEvidenceOrigin = { tapeId: 't2', index: 1, entry: lineB, surface: 'row' }
let live: Tape[] = [{ id: 't2', entries: [lineA, lineB] } as unknown as Tape]
const deferredControls = [control(0, 'row', true), control(1, 'row', true)]
const queue: Array<() => void> = []
const focused: unknown[] = []
const schedule = (): void => {
  queue.push(() => {
    const { stale, control: found } = resolveOriginFocus(live, deferredOrigin, deferredControls)
    if (!stale && found) focused.push(found)
  })
}
// Unchanged at focus time: the originating line gets focus.
schedule(); queue.shift()!()
assert.deepEqual(focused, [deferredControls[1]])
// Swapped after Back, before focus (reordered entries, and rebuilt copies).
focused.length = 0
schedule()
live = [{ id: 't2', entries: [lineB, lineA] } as unknown as Tape]
queue.shift()!()
assert.equal(focused.length, 0)
schedule()
live = [{ id: 't2', entries: [{ ...lineB, source: srcB }, { ...lineA, source: srcA }] } as unknown as Tape]
queue.shift()!()
assert.equal(focused.length, 0)
assert.equal(resolveOriginFocus(live, deferredOrigin, deferredControls).stale, true)
// Not rendered yet is retryable, not stale.
live = [{ id: 't2', entries: [lineA, lineB] } as unknown as Tape]
assert.deepEqual(resolveOriginFocus(live, deferredOrigin, [control(1, 'row', false)]), { stale: false, control: null })
assert.equal(resolveOriginFocus(undefined, deferredOrigin, deferredControls).stale, true)
console.log('tape evidence origin: ok')
