import assert from 'node:assert/strict'
import {
  addCalculatorMemory,
  calculatorMemoryDecimal,
  clearCalculatorMemory,
  formatCalculatorMemoryCents,
  readCalculatorMemory,
  recallCalculatorMemory,
  setCalculatorMemoryCents,
  subtractCalculatorMemory
} from '../src/renderer/src/calculator-memory'
import {
  formatAmount, newSession, parseSession, tapeKeyPress, tapeRunning, tapeTotal, toExportSpec, toSaved,
  type Session, type Tape
} from '../src/renderer/src/session'
import { addGraphicStamp, ensureGraphicAsset } from '../src/shared/graphic-stamps'

function success(result: ReturnType<typeof addCalculatorMemory>): { session: Session; cents: number } {
  assert.ok('session' in result, 'memory action should succeed')
  return result
}

const source = { page: 'evidence', rect: [0.1, 0.2, 0.3, 0.4], text: '$250.00',
  sourceIndex: 0, fingerprint: 'a'.repeat(64) } as const
const tape: Tape = {
  id: 'tape', page: 'page', nx: 0.5, ny: 0.5,
  entries: [{ value: 250, op: '+', source: { ...source, rect: [...source.rect] } }]
}
const original = newSession()
const session = { ...original, tapes: [tape] }
const originalJson = JSON.stringify(session)

assert.equal(readCalculatorMemory(session), null)
assert.equal(calculatorMemoryDecimal(session), null)
assert.equal(recallCalculatorMemory(session), null)
assert.equal(clearCalculatorMemory(session), session, 'MC on empty is a no-op')

const zero = success(addCalculatorMemory(session, { buffer: '0.00' }))
assert.equal(zero.cents, 0)
assert.equal(zero.session.formatVersion, 10, 'live stored zero advertises format 10')
assert.equal(readCalculatorMemory(zero.session), 0, 'explicit zero is not empty')
assert.equal(calculatorMemoryDecimal(zero.session), '0.00')
assert.deepEqual(recallCalculatorMemory(zero.session), { decimal: '0.00' })
assert.equal(clearCalculatorMemory(zero.session).calculatorMemoryCents, undefined)
assert.equal(clearCalculatorMemory(zero.session).formatVersion, 8)

const first = success(addCalculatorMemory(session, { buffer: '0.10', tape }))
const second = success(addCalculatorMemory(first.session, { buffer: '0.20' }))
assert.equal(second.cents, 30, 'decimal inputs add in exact cents')
assert.equal(success(addCalculatorMemory(session, { buffer: '1,234.56' })).cents, 123456)
const negative = success(subtractCalculatorMemory(second.session, { buffer: '2.50' }))
assert.equal(negative.cents, -220)
assert.equal(calculatorMemoryDecimal(negative.session), '-2.20')
assert.equal(formatCalculatorMemoryCents(-123456), '-1,234.56')
assert.deepEqual(recallCalculatorMemory(negative.session), { decimal: '-2.20' })
assert.equal(success(subtractCalculatorMemory(session, { buffer: '-2.50' })).cents, 250)

const fromTape = success(addCalculatorMemory(session, { tape }))
assert.equal(fromTape.cents, 25000)
assert.equal(tapeRunning(tape.entries).at(-1), 250)
assert.equal(JSON.stringify(session), originalJson, 'memory actions do not edit source-$250 evidence')
assert.equal(fromTape.session.tapes, session.tapes, 'existing tape objects remain unchanged')

// The historical tape rounds each JS step. Memory reads that displayed total,
// without silently changing the arithmetic of old saved tapes.
const legacy: Tape = { ...tape, entries: [{ value: 1.005, op: '+' }, { value: 2.675, op: '+' }] }
assert.deepEqual(tapeRunning(legacy.entries), [1, 3.68])
assert.equal(success(addCalculatorMemory(session, { tape: legacy })).cents, 368)

for (const bad of ['', '1.001', '-2.675', '1,2.00', '1e2', 'Infinity', '12.345',
  '90071992547409.92', '1'.repeat(129)]) {
  const result = addCalculatorMemory(session, { buffer: bad })
  assert.ok('error' in result, `refuse ${bad.slice(0, 20)}`)
}
assert.ok('error' in addCalculatorMemory(session, {} as never), 'no tape or buffer is refused')
assert.ok('error' in setCalculatorMemoryCents(session, Number.MAX_SAFE_INTEGER + 1))
assert.ok('error' in addCalculatorMemory(
  { ...session, calculatorMemoryCents: Number.MAX_SAFE_INTEGER }, { buffer: '0.01' }
), 'positive overflow')
assert.ok('error' in subtractCalculatorMemory(
  { ...session, calculatorMemoryCents: -Number.MAX_SAFE_INTEGER }, { buffer: '0.01' }
), 'negative overflow')
assert.ok('error' in addCalculatorMemory(session, { tape: { ...tape, entries: [{ value: 1e20, op: '+' }] } }),
  'unrepresentable tape total refused')

// MR must re-key the same cents through today's parser and Math.round step.
// Nearby values around the double mantissa boundary do not all survive.
const high = Number.MAX_SAFE_INTEGER
const highStored = success(addCalculatorMemory(session, { buffer: '90071992547409.91' }))
assert.equal(highStored.cents, high)
assert.equal(calculatorMemoryDecimal(highStored.session), '90071992547409.91')
assert.equal(formatCalculatorMemoryCents(high), '90,071,992,547,409.91')
let safeRecalls = 0
let refusedRecalls = 0
for (const cents of [high - 3, high - 2, high - 1, high, -(high - 3), -(high - 2), -(high - 1), -high]) {
  const state = { ...session, calculatorMemoryCents: cents }
  const exact = calculatorMemoryDecimal(state)
  assert.ok(exact)
  const recall = recallCalculatorMemory(state)
  const parsed = Number(exact)
  const expectedSafe = Math.round(parsed * 100) === cents
  assert.equal(!!recall && 'decimal' in recall, expectedSafe, `MR replay ${cents}`)
  if (expectedSafe) {
    safeRecalls++
    assert.deepEqual(recall, { decimal: exact })
  } else {
    refusedRecalls++
    assert.ok(recall && 'error' in recall)
  }
}
assert.ok(safeRecalls > 0 && refusedRecalls > 0, 'neighboring high values exercise both MR outcomes')

// MR fills the real tape buffer. Its eligibility must agree with the actual
// keypad transition and the final figure the preparer sees, for either sign.
for (const cents of [0, 1, -1, 25, -25, ...Array.from({ length: 101 }, (_, index) => high - index),
  ...Array.from({ length: 101 }, (_, index) => -(high - index))]) {
  const state = { ...session, calculatorMemoryCents: cents }
  const recalled = recallCalculatorMemory(state)
  if (!recalled || 'error' in recalled) continue
  const expectedAdd = recalled.decimal
  const expectedSubtract = cents === 0 ? '-0.00' : expectedAdd.startsWith('-')
    ? expectedAdd.slice(1) : `-${expectedAdd}`
  for (const [key, expected] of [['+', expectedAdd], ['-', expectedSubtract], ['Enter', expectedAdd]] as const) {
    const transition = tapeKeyPress({ entries: [], buffer: recalled.decimal, op: '+' }, key)
    assert.equal(transition.entries.length, 1, `MR ${cents} and ${key} must commit one row`)
    const display = formatAmount(tapeTotal(transition.entries)).replaceAll(',', '')
    assert.equal(display, expected, `MR ${cents} via ${key} changes the displayed cents`)
    assert.equal(formatAmount(tapeRunning(transition.entries).at(-1) ?? 0).replaceAll(',', ''), expected)
  }
}

const saved = toSaved(fromTape.session)
assert.equal(saved.calculatorMemoryCents, 25000)
assert.equal(saved.formatVersion, 10, 'a saved register requires a reader that understands memory')
const reopened = parseSession(JSON.parse(JSON.stringify(saved)))
assert.ok('session' in reopened)
assert.equal(reopened.session.calculatorMemoryCents, 25000)
assert.equal(reopened.session.formatVersion, 10)
const savedZero = toSaved(zero.session)
assert.ok(Object.hasOwn(savedZero, 'calculatorMemoryCents'))
assert.equal(savedZero.calculatorMemoryCents, 0)
assert.equal(savedZero.formatVersion, 10, 'stored zero still needs a v10 reader')
const old = parseSession(JSON.parse(JSON.stringify(toSaved(session))))
assert.ok('session' in old)
assert.equal(old.session.calculatorMemoryCents, undefined, 'legacy absence remains empty')
assert.equal(old.session.formatVersion, 8)
assert.equal(toSaved({ ...session, calculatorMemoryCents: -0 }).calculatorMemoryCents, 0)
assert.equal(toSaved(clearCalculatorMemory(saved)).formatVersion, 8,
  'cleared text-only binder returns to v8')
for (const version of [8, 9]) {
  const incompatible = parseSession({ ...saved, formatVersion: version })
  assert.ok('error' in incompatible && /format 10/.test(incompatible.error),
    'an old-format file must not silently carry memory')
}

const asset = { id: 'a'.repeat(64), width: 1, height: 1, pngBase64: 'iVBORw0KGgo=' }
const withGraphic = addGraphicStamp(session,
  { label: 'RC', meaning: 'Recalculated', assetId: asset.id }, asset)
assert.equal(toSaved(withGraphic).formatVersion, 9, 'graphics without memory remain v9')
const both = addGraphicStamp(saved,
  { label: 'RC', meaning: 'Recalculated', assetId: asset.id }, asset)
assert.equal(both.formatVersion, 10, 'graphic additions retain live v10 memory')
assert.equal(toSaved(both).formatVersion, 10)
assert.equal(toSaved(clearCalculatorMemory(both)).formatVersion, 9,
  'cleared graphic binder returns to v9')
assert.equal(clearCalculatorMemory(both).formatVersion, 9,
  'live cleared graphic binder returns to v9')
const restoredArtwork = ensureGraphicAsset({ ...both, graphicAssets: {} }, asset)
assert.equal(restoredArtwork.formatVersion, 10, 'armed graphic restoration retains live v10 memory')
const parsedGraphicMemory = parseSession(JSON.parse(JSON.stringify(toSaved(both))))
assert.ok('session' in parsedGraphicMemory && parsedGraphicMemory.session.formatVersion === 10)

for (const bad of [null, '0', 1.5, Number.MAX_SAFE_INTEGER + 1, NaN]) {
  const broken = { ...saved, calculatorMemoryCents: bad }
  const parsed = parseSession(broken)
  assert.ok('error' in parsed && /memory/i.test(parsed.error), 'invalid saved memory is explicit')
  assert.throws(() => toSaved(broken as Session), /memory/i)
}

const editable = toExportSpec(fromTape.session, '/tmp/working.pdf', { embedSession: true })
const recipient = toExportSpec(fromTape.session, '/tmp/recipient.pdf', { flatten: true, embedSession: true })
assert.equal(editable.session?.calculatorMemoryCents, 25000)
assert.equal(editable.session?.formatVersion, 10)
assert.equal(recipient.session, undefined, 'recipient copy excludes private register')
assert.ok(!JSON.stringify(recipient).includes('calculatorMemoryCents'))
assert.equal(JSON.stringify(session), originalJson)

console.log('calculator memory model and serialization: passed')
