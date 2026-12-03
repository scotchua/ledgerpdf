import assert from 'node:assert/strict'
import { formatAmount, tapeRunning, toTapeEntry, type Tape } from '../src/renderer/src/session'
import { tapeExport, tapeRowsTsv } from '../src/renderer/src/tape-export'

const source = { page: 'pg_source', rect: [0.1, 0.2, 0.3, 0.4], text: 'Private source text',
  context: 'Follow up with client', sourceIndex: 1, fingerprint: 'a'.repeat(64) } as const
const tape: Tape = {
  id: 'tp_test', page: 'pg_tape', nx: 0.5, ny: 0.5, section: 2,
  title: 'Private caption', created: '', author: '',
  entries: [
    { value: 1.005, op: '+', note: 'Private line comment' },
    { value: 2.005, op: '+', source: { ...source, rect: [...source.rect] } },
    { value: -0.5, op: '-' },
    { value: 0.35, op: '×' },
    { value: 3, op: '÷' }
  ]
}
const before = JSON.stringify(tape)
assert.deepEqual(tapeExport(tape), {
  rows: [
    { operation: '+', amount: '1.005', runningResult: '1.00', origin: 'manual' },
    { operation: '+', amount: '2.005', runningResult: '3.01', origin: 'linked', sourcePageId: 'pg_source' },
    { operation: '-', amount: '-0.5', runningResult: '3.51', origin: 'manual' },
    { operation: '×', amount: '0.35', runningResult: '1.23', origin: 'manual' },
    { operation: '÷', amount: '3', runningResult: '0.41', origin: 'manual' }
  ], total: '0.41'
})
assert.equal(tapeRowsTsv(tape), 'Operation\tAmount\tRunning result\n' +
  'Add\t1.005\t1.00\nAdd\t2.005\t3.01\nSubtract\t-0.5\t3.51\nMultiply\t0.35\t1.23\nDivide\t3\t0.41\nTotal\t\t0.41')
for (const secret of ['Private caption', 'Private line comment', 'Private source text',
  'Follow up with client', source.fingerprint]) {
  assert.ok(!tapeRowsTsv(tape).includes(secret), `excluded ${secret}`)
  assert.ok(!JSON.stringify(tapeExport(tape)).includes(secret), `structured rows exclude ${secret}`)
}
assert.equal(JSON.stringify(tape), before, 'export is read only')

const legacy = { ...tape, entries: [1200, 340, -50] as unknown as Tape['entries'] }
assert.deepEqual(tapeExport(legacy).rows.map((row) => [row.operation, row.amount, row.runningResult]), [
  ['+', '1200', '1200.00'], ['+', '340', '1540.00'], ['-', '50', '1490.00']
])
assert.equal(tapeExport(legacy).total, '1490.00')
assert.equal(tapeExport({ ...tape, entries: [toTapeEntry(1e-7)] }).rows[0].amount, '0.0000001')
// These are the existing Math.round(value * 100) results, not a new decimal
// arithmetic policy: 1.005 becomes 1.00 and 2.675 becomes 2.68 in JS.
const halfCents = { ...tape, entries: [toTapeEntry(1.005), toTapeEntry(2.675)] }
assert.deepEqual(tapeRunning(halfCents.entries), [1, 3.68])
assert.deepEqual(tapeExport(halfCents).rows.map((row) => row.runningResult), ['1.00', '3.68'])
assert.equal(tapeExport(halfCents).total, formatAmount(tapeRunning(halfCents.entries).at(-1)!).replaceAll(',', ''))
assert.equal(tapeRowsTsv(halfCents), 'Operation\tAmount\tRunning result\nAdd\t1.005\t1.00\nAdd\t2.675\t3.68\nTotal\t\t3.68')
console.log('tape arithmetic export: passed')
