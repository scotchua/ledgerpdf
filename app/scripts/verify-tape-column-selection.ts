import { selectAppendCells as cellsInSelectedColumns } from '../src/renderer/src/components/DocumentIntelligence/table-transfer'
/**
 * Checks for the Workpapers "Selected table columns" CSV draft model.
 *
 * Run from app/:
 *   npx esbuild scripts/verify-tape-column-selection.ts --bundle --platform=node \
 *     --format=cjs --outfile=out/verify-tape-column-selection.cjs --log-level=warning \
 *     && node out/verify-tape-column-selection.cjs
 *
 * Pure model checks on synthetic data: no GUI, no engine process, no network, no files.
 */
import assert from 'node:assert/strict'
import {
  parseTapeColumnsDraft,
  type TapeColumnsDraftResult
} from '../src/renderer/src/components/DocumentIntelligence/tape-column-selection'
import {
  appendCellsToSessionTape,
  createSessionTapeFromTableColumns,
  type ExtractedCellInput
} from '../src/renderer/src/components/DocumentIntelligence/tape-bridge'
import { addTape, type Session, type Tape } from '../src/renderer/src/session'

let failures = 0
let passed = 0
function check(name: string, fn: () => void): void {
  try {
    fn()
    passed += 1
  } catch (error) {
    failures += 1
    console.error(`FAIL ${name}\n  ${error instanceof Error ? error.stack ?? error.message : String(error)}`)
  }
}

function accepted(draft: string): number[] {
  const res = parseTapeColumnsDraft(draft)
  assert.ok(res.ok, `expected ${JSON.stringify(draft)} to be accepted, got ${JSON.stringify(res)}`)
  return res.cols
}

function refused(draft: string, reason: Exclude<TapeColumnsDraftResult, { ok: true }>['reason']): void {
  const res = parseTapeColumnsDraft(draft)
  assert.equal(res.ok, false, `expected ${JSON.stringify(draft)} to be refused`)
  if (res.ok) return
  assert.equal(res.reason, reason, JSON.stringify(draft))
  assert.ok(res.message.length > 0, 'a refusal always explains itself')
  // No silent fallback: a refusal carries no columns at all.
  assert.equal('cols' in res, false, JSON.stringify(draft))
}

// ------------------------------------------------------------- accepted

check('single columns parse, including a valid 0', () => {
  assert.deepEqual(accepted('1'), [1])
  assert.deepEqual(accepted('0'), [0])
  assert.deepEqual(accepted('  0  '), [0])
  assert.deepEqual(accepted('12'), [12])
  assert.deepEqual(accepted('0,1'), [0, 1])
})

check('optional spaces around entries are allowed', () => {
  assert.deepEqual(accepted(' 1 , 2 '), [1, 2])
  assert.deepEqual(accepted('1,2'), [1, 2])
  assert.deepEqual(accepted('1 ,2'), [1, 2])
  assert.deepEqual(accepted('1,   2'), [1, 2])
})

check('distinct columns keep the order typed', () => {
  assert.deepEqual(accepted('3,1,2'), [3, 1, 2])
  assert.deepEqual(accepted('2,0'), [2, 0])
})

check('duplicates are removed, keeping first appearance', () => {
  const one = parseTapeColumnsDraft('1,1')
  assert.deepEqual(one, { ok: true, cols: [1], duplicatesRemoved: 1 })
  const many = parseTapeColumnsDraft('2,1,2,1, 2')
  assert.deepEqual(many, { ok: true, cols: [2, 1], duplicatesRemoved: 3 })
  assert.deepEqual(accepted('0,0'), [0])
  // Leading zeros are still decimal digits and name the same column.
  assert.deepEqual(accepted('1,01'), [1])
  assert.deepEqual(accepted('0,00'), [0])
})

check('the largest safe integer is accepted', () => {
  assert.deepEqual(accepted(String(Number.MAX_SAFE_INTEGER)), [Number.MAX_SAFE_INTEGER])
})

// -------------------------------------------------------------- refused

check('empty drafts are refused, never defaulted to a column', () => {
  for (const draft of ['', ' ', '    ']) refused(draft, 'empty')
})

check('blank entries and trailing commas are refused, not read as column 0', () => {
  for (const draft of [',', '1,', '1, ', ',1', ' ,1', '1,,2', '1, ,2', ',,', '0,']) refused(draft, 'blank-entry')
  const res = parseTapeColumnsDraft('1,2,')
  assert.ok(!res.ok)
  assert.equal(res.position, 3)
})

check('intermediate typing states are refused and leave the draft to the user', () => {
  // Keystroke by keystroke toward "10,2": only complete states are usable.
  const steps: Array<[string, boolean]> = [['1', true], ['10', true], ['10,', false], ['10,2', true]]
  for (const [draft, ok] of steps) assert.equal(parseTapeColumnsDraft(draft).ok, ok, draft)
  // Backspacing everything does not snap back to column 1.
  refused('', 'empty')
  for (const draft of ['-', '1.', '1e', '+', '1 2']) refused(draft, 'invalid-entry')
})

check('scientific notation is refused', () => {
  for (const draft of ['1e0', '1E2', '1e+1', '2e-0', '0e0', '1,1e1']) refused(draft, 'invalid-entry')
})

check('negatives and signs are refused', () => {
  for (const draft of ['-1', '-0', '1,-2', '+1', '1,+2', '−1']) refused(draft, 'invalid-entry')
})

check('decimals, radix prefixes, words and non-ASCII digits are refused', () => {
  for (const draft of ['1.0', '1.5', '.5', '0x1', '0b1', '0o7', 'Infinity', 'NaN', 'one', '1_000',
    '１', '١', '1\t', '\n1', '1;2', '1 2', '[1]', 'null']) {
    refused(draft, 'invalid-entry')
  }
})

check('unsafe integers are refused', () => {
  for (const draft of ['9007199254740992', '9007199254740993', '1' + '0'.repeat(400), '1,99999999999999999999']) {
    refused(draft, 'unsafe-entry')
  }
})

check('the first bad entry is reported by position', () => {
  const res = parseTapeColumnsDraft('1, 2, x, ,')
  assert.ok(!res.ok)
  assert.equal(res.reason, 'invalid-entry')
  assert.equal(res.position, 3)
})

// ------------------------------------------------ create / append parity

function pdfSession(): Session {
  return {
    formatVersion: 14,
    sources: [{ id: 'src', path: 'synthetic.pdf', name: 'synthetic.pdf', nPages: 1, kind: 'pdf',
      fingerprint: { sha256: 'f'.repeat(64), size: 1, mtime_ns: 0 }, outline: [] }],
    pages: [{ id: 'p0', source: 'src', index: 0, rotate: 0 }],
    seq: 1
  }
}

/** Synthetic table: col 0 = 10/20/30, col 1 = 100/200/300, col 2 = 1,000/2,000/3,000. */
function syntheticCells(): ExtractedCellInput[] {
  const cells: ExtractedCellInput[] = [
    { row: 0, col: 0, text: 'A', isHeader: true },
    { row: 0, col: 1, text: 'B', isHeader: true },
    { row: 0, col: 2, text: 'C', isHeader: true }
  ]
  for (let r = 1; r <= 3; r += 1) {
    cells.push({ row: r, col: 0, text: `${r * 10}.00` })
    cells.push({ row: r, col: 1, text: `${r * 100}.00` })
    cells.push({ row: r, col: 2, text: `${r},000.00` })
  }
  return cells
}

function tapeCents(tape: Tape): number {
  return tape.entries.reduce((sum, e) => sum + (e.op === '-' ? -1 : 1) * Math.round(e.value * 100), 0)
}

function viaCreate(draft: string): { count: number; cents: number } {
  const parsed = parseTapeColumnsDraft(draft)
  assert.ok(parsed.ok, draft)
  const res = createSessionTapeFromTableColumns(pdfSession(), {
    pageId: 'p0', title: 'Synthetic', cells: syntheticCells(), selectedCols: parsed.cols, labelCol: 0
  })
  const tape = res.session.tapes!.find((t) => t.id === res.tapeId)!
  return { count: res.addedEntries, cents: tapeCents(tape) }
}

function viaAppend(draft: string): { count: number; cents: number } {
  const parsed = parseTapeColumnsDraft(draft)
  assert.ok(parsed.ok, draft)
  const empty = addTape(pdfSession(), { page: 'p0', nx: 0.5, ny: 0.5, title: 'Target', entries: [] })
  const res = appendCellsToSessionTape(empty.session, empty.id, 'p0', cellsInSelectedColumns(syntheticCells(), parsed.cols))
  assert.equal(res.error, undefined)
  const tape = res.session.tapes!.find((t) => t.id === empty.id)!
  return { count: res.addedEntries, cents: tapeCents(tape) }
}

check('duplicate columns never double count in Create or Append', () => {
  assert.deepEqual(viaCreate('1,1'), { count: 3, cents: 60000 })
  assert.deepEqual(viaAppend('1,1'), { count: 3, cents: 60000 })
  assert.deepEqual(viaCreate('1, 1 ,1'), viaCreate('1'))
})

check('Create and Append use the same columns for every accepted draft', () => {
  const expected: Record<string, { count: number; cents: number }> = {
    '0': { count: 3, cents: 6000 },
    '1': { count: 3, cents: 60000 },
    '2': { count: 3, cents: 600000 },
    '2,1,2': { count: 6, cents: 660000 },
    '0, 2': { count: 6, cents: 606000 },
    '0,1,2,0': { count: 9, cents: 666000 }
  }
  for (const [draft, want] of Object.entries(expected)) {
    assert.deepEqual(viaCreate(draft), want, `create ${draft}`)
    assert.deepEqual(viaAppend(draft), want, `append ${draft}`)
  }
})

check('column 0 selects column 0, not the default column 1', () => {
  const zero = cellsInSelectedColumns(syntheticCells(), accepted('0'))
  assert.deepEqual(zero.map((c) => c.col), [0, 0, 0])
  assert.deepEqual(zero.map((c) => c.text), ['10.00', '20.00', '30.00'])
})

check('Append cell selection skips headers and keeps selected column order', () => {
  const picked = cellsInSelectedColumns(syntheticCells(), accepted('2,1'))
  assert.equal(picked.some((c) => c.isHeader), false)
  assert.deepEqual(picked.map((c) => [c.row, c.col]), [[1, 2], [1, 1], [2, 2], [2, 1], [3, 2], [3, 1]])
})

check('a refused draft offers no columns for either action', () => {
  for (const draft of ['', '1,', '1,,2', '1e0', '-1', '9007199254740992']) {
    const res = parseTapeColumnsDraft(draft)
    assert.equal(res.ok, false, draft)
    assert.equal('cols' in res, false, draft)
  }
})

if (failures) {
  console.error(`Tape column selection: ${failures} failed, ${passed} passed`)
  process.exit(1)
}
console.log(`Tape column selection checks passed (${passed})`)
