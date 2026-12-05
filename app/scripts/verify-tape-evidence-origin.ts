import assert from 'node:assert/strict'
import { evidenceOriginCurrent, pickOriginControl, type TapeEvidenceOrigin } from '../src/renderer/src/tape-evidence-origin'
import type { Tape, TapeEntry } from '../src/renderer/src/session'

const source = { page: 'p1', rect: [0.1, 0.1, 0.2, 0.2], text: '10.00' } as unknown as NonNullable<TapeEntry['source']>
const entries = Array.from({ length: 7 }, () => ({ value: 1000, op: '+', source }) as unknown as TapeEntry)
const tape = { id: 't2', entries } as unknown as Tape
const origin: TapeEvidenceOrigin = { tapeId: 't2', index: 6, entry: entries[6], surface: 'row' }

assert.equal(evidenceOriginCurrent(tape, origin), true)
// Duplicate evidence on another line is not the origin.
assert.equal(evidenceOriginCurrent({ ...tape, entries: entries.slice(0, 6) } as Tape, origin), false)
assert.equal(evidenceOriginCurrent({ ...tape, entries: [...entries.slice(0, 5), { ...entries[6] }, entries[6]] } as Tape, origin), false)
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
console.log('tape evidence origin: ok')
