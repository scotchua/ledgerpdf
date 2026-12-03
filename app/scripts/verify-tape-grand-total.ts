import assert from 'node:assert/strict'
import { grandTotal } from '../src/renderer/src/tape-grand-total'
import { BINDER_SOURCE_ID, formatBinderPageLabel, newSession, tapeRunning, tapeRunningCents,
  type Session, type Tape } from '../src/renderer/src/session'

const fingerprint = 'a'.repeat(64)
const pages = [
  { id: 'p1', source: BINDER_SOURCE_ID, index: 0, rotate: 0, sourceLabel: 'iv',
    evidenceOrigin: { fingerprint, sourceIndex: 0 } },
  { id: 'p2', source: BINDER_SOURCE_ID, index: 1, rotate: 0, sourceLabel: 'v',
    evidenceOrigin: { fingerprint, sourceIndex: 1 } },
  { id: 'p3', source: BINDER_SOURCE_ID, index: 2, rotate: 0, sourceLabel: 'vi',
    evidenceOrigin: { fingerprint, sourceIndex: 2 } }
]
const source = { page: 'p2', rect: [0.1, 0.2, 0.3, 0.4] as [number, number, number, number],
  text: '(2.20)', sourceIndex: 1, fingerprint }
const tapes: Tape[] = [
  { id: 'tp_a', page: 'p1', nx: 0.5, ny: 0.5, title: 'Receipt',
    entries: [{ value: 1.005, op: '+' }, { value: 2.675, op: '+' }],
    footing: { expectedCents: 350, toleranceCents: 0 } },
  { id: 'tp_b', page: 'p2', nx: 0.5, ny: 0.5, title: 'Credit',
    entries: [{ value: 2.2, op: '-', source }] },
  { id: 'tp_zero', page: 'p3', nx: 0.5, ny: 0.5,
    entries: [{ value: 0, op: '+' }] }
]
const session: Session = { ...newSession(), pages, tapes, footingExceptions: [{
  id: 'fx_1', page: 'p1', tapeId: 'tp_a', detail: 'Recorded open discrepancy',
  actor: 'human', created: '2026-12-03T00:00:00.000Z', followUps: []
}] }
const before = JSON.stringify(session)
const result = grandTotal(session, ['tp_b', 'tp_a', 'tp_zero'])
assert.equal(result.cents, 148)
assert.equal(result.decimal, '1.48')
assert.deepEqual(result.rows.map((row) => [row.tapeId, row.cents, row.decimal, row.currentDifferenceCents]), [
  ['tp_b', -220, '-2.20', null], ['tp_a', 368, '3.68', 18], ['tp_zero', 0, '0.00', null]
])
assert.deepEqual(result.rows.map((row) => row.openFindings), [[], [
  { id: 'fx_1', pageId: 'p1', detail: 'Recorded open discrepancy' }
], []])
assert.equal(result.rows[1].pageNumber, 1)
assert.equal(result.rows[1].pageLabel, formatBinderPageLabel(session, 0))
assert.equal(result.rows[2].title, 'Calculator tape')
assert.equal(JSON.stringify(session), before, 'aggregate never mutates exceptions or evidence')
assert.equal(session.footingExceptions?.length, 1)
assert.deepEqual(grandTotal({ ...session, footingExceptions: [] }, ['tp_a']).rows[0].openFindings, [],
  'a calculation alone cannot invent an open finding')
assert.equal(grandTotal({ ...session, footingExceptions: [] }, ['tp_a']).rows[0].currentDifferenceCents, 18,
  'current arithmetic remains separate from an open finding')
const originalFinding = session.footingExceptions![0]
const moreFindings = [{ ...originalFinding, id: 'fx_2', detail: 'Second saved finding' },
  { ...originalFinding, id: 'fx_3', page: 'p2', detail: 'Earlier page finding' }]
const savedFindings = [originalFinding, ...moreFindings]
const changedTape = { ...tapes[0], page: 'p3', entries: [{ value: 3.5, op: '+' }] as Tape['entries'] }
const changed: Session = { ...session, tapes: [changedTape], footingExceptions: savedFindings,
  statuses: { p1: { status: 'reviewed', by: 'AB' } } }
const changedRow = grandTotal(changed, ['tp_a']).rows[0]
assert.equal(changedRow.currentDifferenceCents, 0)
assert.deepEqual(changedRow.openFindings, [
  { id: 'fx_1', pageId: 'p1', detail: 'Recorded open discrepancy' },
  { id: 'fx_2', pageId: 'p1', detail: 'Second saved finding' },
  { id: 'fx_3', pageId: 'p2', detail: 'Earlier page finding' }
], 'all saved findings retain original pages, order and text after move/review/zero difference')
assert.deepEqual(grandTotal({ ...changed, tapes: [{ ...changedTape, footing: undefined }] },
  ['tp_a']).rows[0], { ...changedRow, currentDifferenceCents: null },
  'missing current footing does not erase saved open findings')
assert.equal(grandTotal({ ...session, tapes: [{ ...tapes[1], entries: [{ value: 2.2, op: '-',
  source: { ...source, text: '2.20' } }] }] }, ['tp_b']).cents, -220,
  'a positive printed figure may intentionally be subtracted')

const expectRefusal = (state: Session, ids: string[], reason: RegExp): void => {
  assert.throws(() => grandTotal(state, ids), reason)
}
for (const ids of [[], ['tp_a', 'tp_a'], ['missing'], [' '], Array(101).fill('tp_a')]) {
  expectRefusal(session, ids, /distinct stable tape IDs|missing or duplicated/)
}
expectRefusal({ ...session, tapes: [...tapes, tapes[0]] }, ['tp_a'], /duplicated/)
expectRefusal({ ...session, pages: pages.slice(1) }, ['tp_a'], /missing page/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [] }] }, ['tp_a'], /valid lines/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 1, op: 'bad' }] as never }] },
  ['tp_a'], /invalid line/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: Infinity, op: '+' }] }] },
  ['tp_a'], /invalid line/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 1, op: '+' }, { value: 0, op: '÷' }] }] },
  ['tp_a'], /divides by zero/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 1e20, op: '+' }] }] },
  ['tp_a'], /exact cent range/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 45035996273704.95, op: '+' }] }] },
  ['tp_a'], /ambiguous large money operand/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 1, op: '+',
  source: { ...source, fingerprint: 'b'.repeat(64) } }] }] }, ['tp_a'], /unavailable source/)
expectRefusal({ ...session, tapes: [tapes[1], { ...tapes[0], entries: [{ value: 2.2, op: '-', source }] }] },
  ['tp_b', 'tp_a'], /same printed occurrence twice/)
expectRefusal({ ...session, tapes: [tapes[1], { ...tapes[0], entries: [{ value: 2.2, op: '-',
  source: { ...source, rect: [0.100009, 0.200009, 0.300009, 0.400009] } }] }] },
  ['tp_b', 'tp_a'], /same printed occurrence twice/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 2.21, op: '-', source }] }] },
  ['tp_a'], /linked figure.*disagrees/)
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: 1.005, op: '+',
  source: { ...source, text: '1.00' } }] }] }, ['tp_a'], /linked figure.*disagrees/)
const alias = { id: 'p4', source: BINDER_SOURCE_ID, index: 3, rotate: 90,
  evidenceOrigin: { fingerprint, sourceIndex: 1 } }
for (const rect of [[0.6, 0.1, 0.8, 0.3], [0.7, 0.6, 0.9, 0.8], [0.2, 0.7, 0.4, 0.9]]) {
  expectRefusal({ ...session, pages: [...pages, alias], tapes: [tapes[1], { ...tapes[1],
    id: 'tp_rot', page: 'p4', entries: [{ value: 2.2, op: '-', source: {
      ...source, page: 'p4', rect: rect as [number, number, number, number]
    } }] }] }, ['tp_b', 'tp_rot'], /same printed occurrence twice/)
}
expectRefusal({ ...session, tapes: [{ ...tapes[0], entries: [{ value: Number.MAX_SAFE_INTEGER / 100, op: '+' },
  { value: 1, op: '+' }] }] }, ['tp_a'], /range|ambiguous/)
assert.deepEqual(grandTotal({ ...session, tapes: [{ ...tapes[0], footing: undefined,
  entries: [{ value: 2, op: '+' }, { value: 3, op: '×' }, { value: 4, op: '÷' }] }] },
  ['tp_a']).rows.map((row) => row.cents), [150], 'multiplies and divides round each step')
const firstNegative = [{ value: 2.675, op: '-' as const }, { value: 1.005, op: '+' as const }]
assert.deepEqual(tapeRunningCents(firstNegative), [-267, -167])
assert.deepEqual(tapeRunning(firstNegative), [-2.67, -1.67])
assert.equal(grandTotal({ ...session, tapes: [{ ...tapes[0], footing: undefined,
  entries: firstNegative }] }, ['tp_a']).rows[0].cents, -167,
  'first-entry sign and half-cent rounding use the existing tape replay')

const large = (id: string, negative = false): Tape => ({ id, page: 'p1', nx: 0.5, ny: 0.5,
  entries: [{ value: 50_000_000_000_000, op: negative ? '-' : '+' }] })
const cancel = { ...session, tapes: [large('a'), large('b'), large('c', true)], footingExceptions: [] }
for (const order of [['a', 'b', 'c'], ['c', 'b', 'a']]) {
  assert.equal(grandTotal(cancel, order).cents, 5_000_000_000_000_000,
    'exact BigInt aggregate may temporarily exceed safe cents when contributions cancel')
}

// Full supported size: 100 tapes × 1,000 distinct linked figures. The indexed
// occurrence lookup avoids an O(N²) scan of all preceding source rows.
const many = Array.from({ length: 100 }, (_, tapeIndex): Tape => ({
  id: `tp_scale_${tapeIndex}`, page: 'p2', nx: 0.5, ny: 0.5,
  entries: Array.from({ length: 1000 }, (_, line) => {
    const x = (tapeIndex + 0.5) / 100
    const y = (line + 0.5) / 1000
    return { value: 0.01, op: '+', source: {
      page: 'p2', rect: [x, y, x + 0.0001, y + 0.0001] as [number, number, number, number],
      text: '0.01', sourceIndex: 1, fingerprint
    } }
  })
}))
const scaled = grandTotal({ ...session, tapes: many, footingExceptions: [] }, many.map((tape) => tape.id))
assert.equal(scaled.rows.length, 100)
assert.equal(scaled.cents, 100_000)
assert.equal(scaled.decimal, '1000.00')
console.log('tape grand total: passed')
