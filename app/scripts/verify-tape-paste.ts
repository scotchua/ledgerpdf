/**
 * Reviewed tape paste checks: parser, preview, commit and history.
 * Synthetic data only. Non-ASCII characters are built from character codes,
 * so this file stays plain ASCII.
 */
import assert from 'node:assert/strict'
import {
  addTape, compareTapeToStated, formatAmount, newSession, parseSession, pushTapeEntry, tapeLines,
  tapeRunningCents, tapeSourceAvailable, tapeTotal, toSaved, updateTapeEntry,
  type Session, type Tape, type TapeEntry, type TapeSource
} from '../src/renderer/src/session'
import { tapeExport } from '../src/renderer/src/tape-export'
import { HISTORY_LIMIT, type HistoryStacks } from '../src/renderer/src/tape-history'
import {
  PASTE_MAX_ROWS, commitTapePaste, parsePasteText, pasteBlockReason, planTapePaste,
  type PasteFailure, type PasteKeypad, type TapePastePreview
} from '../src/renderer/src/tape-paste'

function check(name: string, body: () => void): void {
  try {
    body()
  } catch (error) {
    console.error(`FAILED: ${name}`)
    throw error
  }
}

const char = (code: number): string => String.fromCharCode(code)
const MULTIPLY = '×'
const DIVIDE = '÷'
const MINUS = char(0x2212)
const EN_DASH = char(0x2013)
const EM_DASH = char(0x2014)
const EURO = char(0x20ac)
const POUND = char(0xa3)
const NBSP = char(0xa0)
const NEL = char(0x85)
const LINE_SEPARATOR = char(0x2028)
const PARAGRAPH_SEPARATOR = char(0x2029)

const sha = 'a'.repeat(64)
const linked: TapeSource = { page: 'pg_1', rect: [0.1, 0.2, 0.3, 0.4], text: '100.00', sourceIndex: 0, fingerprint: sha }
const source = {
  id: 'src_1', path: '/synthetic/ordinary.pdf', name: 'ordinary.pdf', nPages: 1, kind: 'pdf', outline: [],
  fingerprint: { sha256: sha, size: 100, mtime_ns: 1 }
}
const mainEntries: TapeEntry[] = [
  { value: 100, op: '+', source: linked, note: 'Deposit' },
  { value: 25.5, op: '-', addedBy: 'agent' }
]
const clear: PasteKeypad = { buffer: '', op: '+' }

interface Built {
  session: Session
  main: string
  footed: string
}

/** A main editable tape, and a second tape that is footed with an outstanding 250.00 exception. */
function build(entries: TapeEntry[] = mainEntries): Built {
  const binder = {
    ...newSession(), seq: 1, sources: [source],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0, sourceLabel: '' }]
  } as Session
  const first = addTape(binder, { page: 'pg_1', nx: 0.3, ny: 0.3, title: 'Cash', entries })
  const second = addTape(first.session, {
    page: 'pg_1', nx: 0.7, ny: 0.7,
    entries: [{ value: 100, op: '+' }, { value: 150, op: '+' }]
  })
  const checked = compareTapeToStated(second.session, second.id, '500.00')
  if (!('session' in checked)) throw new Error(`fixture could not foot: ${checked.error}`)
  return { session: checked.session, main: first.id, footed: second.id }
}

function tapeOf(session: Session, id: string): Tape {
  const tape = session.tapes?.find((item) => item.id === id)
  if (!tape) throw new Error(`missing tape ${id}`)
  return tape
}

/** The main tape of a fresh fixture, with the given lines. */
function mainTape(entries?: TapeEntry[]): Tape {
  const built = build(entries)
  return tapeOf(built.session, built.main)
}

function previewOf(tape: Tape, text: string): TapePastePreview {
  const plan = planTapePaste(tape, text)
  if (!plan.ok) throw new Error(`expected a preview, got "${plan.message}" ${JSON.stringify(plan.issues)}`)
  return plan.preview
}

function refusal(tape: Tape | undefined, text: string): PasteFailure {
  const plan = planTapePaste(tape, text)
  if (plan.ok) throw new Error(`expected a refusal for ${JSON.stringify(text)}`)
  return plan
}

const lineNumbers = (failure: PasteFailure): number[] => failure.issues.map((issue) => issue.line)
const emptyStacks = (): HistoryStacks => ({ past: [], future: [] })
const centsOf = (text: string): number[] => {
  const parsed = parsePasteText(text)
  if (!parsed.ok) throw new Error(`expected rows, got "${parsed.message}"`)
  return parsed.rows.map((row) => row.cents)
}

/** Exact cents text built from BigInt, independent of the module under test. */
function exactText(cents: number): string {
  const big = BigInt(Math.abs(cents))
  const whole = (big / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${cents < 0 ? '-' : ''}${whole}.${(big % 100n).toString().padStart(2, '0')}`
}

check('accepted layouts keep order, signs and duplicates', () => {
  const rows: Array<[string, number]> = [
    ['1,234.50', 123450], ['$12.00', 1200], ['-5.25', -525], ['5.25-', -525], ['(7.10)', -710],
    ['($8.20)', -820], ['$(9.30)', -930], ['+3', 300], ['+$4.00', 400], ['$-6.00', -600], ['-$6.50', -650],
    [MINUS + '2.50', -250], [MINUS + '$0.75', -75], [MINUS + '.5', -50], ['$' + MINUS + '6.25', -625],
    ['.5', 50], ['0', 0], ['0.00', 0], ['-0.00', 0], ['12.5', 1250], ['007', 700],
    ['  12.34  ', 1234], ['12.34', 1234], ['$1,000,000.01', 100000001]
  ]
  const text = rows.map(([row]) => row).join('\n')
  const parsed = parsePasteText(text)
  assert.ok(parsed.ok)
  if (!parsed.ok) return
  assert.deepEqual(parsed.rows.map((row) => row.cents), rows.map(([, cents]) => cents))
  assert.deepEqual(parsed.rows.map((row) => row.line), rows.map((_, index) => index + 1))
  assert.deepEqual(parsed.blankLines, [])
  assert.equal(parsed.rows.some((row) => Object.is(row.cents, -0)), false, 'never a negative zero')
  assert.equal(parsed.rows[rows.length - 3].text, '12.34', 'surrounding spaces are trimmed')

  const preview = previewOf(mainTape([]), text)
  assert.equal(preview.rows.length, rows.length, 'repeated amounts are all kept')
  assert.equal(preview.totalCents, rows.reduce((sum, [, cents]) => sum + cents, 0))
  assert.equal(preview.totalText, exactText(preview.totalCents))
  assert.equal(preview.beforeText, '0.00')
  assert.deepEqual(preview.appended[2], { value: 5.25, op: '-' })
  assert.deepEqual(preview.appended[16], { value: 0, op: '+' })
})

check('line endings and blank lines are counted, never silent', () => {
  assert.deepEqual(centsOf('1.00\r\n2.00\r\n'), [100, 200])
  const mixed = parsePasteText('1.00\r\n\r\n2.00\n   \n3.00\n')
  assert.ok(mixed.ok)
  if (mixed.ok) {
    assert.deepEqual(mixed.rows.map((row) => row.line), [1, 3, 5])
    assert.deepEqual(mixed.blankLines, [2, 4], 'a final line break is not a blank line')
  }
  const clean = parsePasteText('1.00\n2.00')
  assert.ok(clean.ok && clean.blankLines.length === 0)
  assert.equal(refusal(undefined, '1').kind, 'blocked')
  const tape = mainTape()
  assert.equal(refusal(tape, '').kind, 'empty')
  assert.equal(refusal(tape, '\n').kind, 'empty')
  assert.equal(refusal(tape, '  \r\n \n').kind, 'empty')
  const preview = previewOf(tape, '1.00\n\n\n2.00\n')
  assert.deepEqual(preview.blankLines, [2, 3])
  assert.deepEqual(preview.rows.map((row) => row.line), [1, 4])
})

check('invalid, ambiguous and unsupported rows refuse everything and name the line', () => {
  const tape = mainTape()
  const bad: string[] = [
    '1\t2', '1.00\t', '\t', '1 000', '1 2', '1.00 2.00', '1,00', '1,2345', '12,34', ',123', '1,234,56',
    '1.234', '1.', 'abc', '=SUM(A1)', '1e3', '$1,000.00 CR', '5 DR', '5CR', 'USD 5', EURO + '5', POUND + '5',
    '5%', '--5', '-5-', '(5)-', '-(5)', '(-5)', '+-5', '5+', '(5', '5)', '$$5', '$5$', '1.2.3', 'NaN',
    'Infinity', EN_DASH + '5', EM_DASH + '5', NBSP + '5', '(' + MINUS + '5)', MINUS + '5-', '-' + MINUS + '5',
    'x'.repeat(60), '9'.repeat(30), '99999999999999.99', '90071992547409.92',
    '1' + LINE_SEPARATOR + '2', '1' + PARAGRAPH_SEPARATOR + '2', '1' + NEL + '2', '1\r2', '1\v2', '1\f2'
  ]
  for (const row of bad) {
    const failure = refusal(tape, ['1.00', row, '2.00'].join('\n'))
    assert.equal(failure.kind, 'invalid', JSON.stringify(row))
    assert.deepEqual(lineNumbers(failure), [2], `line of ${JSON.stringify(row)}`)
  }
  const many = refusal(tape, ['1.00', 'x', '2.00', '1 2', '', '3.00\t'].join('\n'))
  assert.deepEqual(lineNumbers(many), [2, 4, 6], 'every offending line is reported')
  const spreadsheet = refusal(tape, '1.00\t2.00\n3.00\t\n\t4.00')
  assert.deepEqual(lineNumbers(spreadsheet), [1, 2, 3], 'empty cells and columns are never collapsed')
})

check('input and row counts are bounded like the tape tools', () => {
  const tape = mainTape([])
  const thousand = Array.from({ length: PASTE_MAX_ROWS }, () => '1.00').join('\n')
  assert.equal(previewOf(tape, thousand).totalText, '1,000.00')
  assert.equal(refusal(tape, `${thousand}\n1.00`).kind, 'invalid')
  const nearFull = mainTape(Array.from({ length: 999 }, (): TapeEntry => ({ value: 1, op: '+' })))
  assert.equal(nearFull.entries.length, 999)
  assert.equal(previewOf(nearFull, '1.00').totalText, '1,000.00')
  assert.equal(refusal(nearFull, '1.00\n2.00').kind, 'invalid', 'existing rows count toward the limit')
  assert.equal(refusal(tape, '1'.repeat(100001)).kind, 'invalid')
  assert.equal(refusal(tape, '\n'.repeat(5000)).kind, 'empty')
  assert.equal(refusal(tape, '\n'.repeat(5001)).kind, 'invalid')
})

check('totals include the tape and use its chained per-step cents rules', () => {
  const chain = mainTape([{ value: 100, op: '+' }, { value: 1.5, op: MULTIPLY }])
  const multiplied = previewOf(chain, '10.00\n(2.50)')
  assert.equal(multiplied.beforeText, '150.00')
  assert.equal(multiplied.totalText, '157.50')
  assert.deepEqual(multiplied.appended, [{ value: 10, op: '+' }, { value: 2.5, op: '-' }])

  // 100.00 / 3 rounds to 33.33 at its own step, and x 3 gives 99.99, not 100.00.
  const divided = build([{ value: 100, op: '+' }, { value: 3, op: DIVIDE }, { value: 3, op: MULTIPLY }])
  const dividedTape = tapeOf(divided.session, divided.main)
  const preview = previewOf(dividedTape, '0.01')
  assert.equal(preview.beforeText, '99.99')
  assert.equal(preview.totalText, '100.00')
  const stepped = mainTape([{ value: 10, op: '+' }, { value: 3, op: MULTIPLY }, { value: 4, op: DIVIDE }])
  assert.equal(previewOf(stepped, '0.50').totalText, '8.00')

  const done = commitTapePaste(emptyStacks(), divided.session, preview, clear)
  assert.equal(done.outcome, 'appended')
  const after = tapeOf(done.session, divided.main)
  assert.deepEqual(tapeRunningCents(after.entries), [10000, 3333, 9999, 10000])
  assert.equal(formatAmount(tapeTotal(after.entries)), preview.totalText)
  assert.equal(tapeExport(after).total, '100.00')

  const empty = mainTape([])
  const negativeFirst = previewOf(empty, '-5.00\n2.00')
  assert.equal(negativeFirst.totalText, '-3.00')
  assert.deepEqual(negativeFirst.appended, [{ value: 5, op: '-' }, { value: 2, op: '+' }])
  const shown = tapeLines({ ...empty, entries: previewOf(empty, '1,234.50').appended })
  assert.ok(shown.some((line) => line.includes('1,234.50')))
})

check('every addend and running total must display the exact cents', () => {
  const tape = mainTape([])
  // Somewhere near the top of the safe range a cent figure prints differently.
  let unprintable = -1
  for (let cents = Number.MAX_SAFE_INTEGER; cents > Number.MAX_SAFE_INTEGER - 5000; cents -= 1) {
    if (formatAmount(cents / 100) !== exactText(cents)) {
      unprintable = cents
      break
    }
  }
  assert.ok(unprintable > 0, 'the boundary exists')
  const unprintableText = exactText(unprintable)
  for (const text of ['$' + unprintableText, '(' + unprintableText + ')', '-' + unprintableText, unprintableText + '-']) {
    const failure = refusal(tape, `1.00\n${text}`)
    assert.deepEqual(lineNumbers(failure), [2], text)
  }

  // A large amount that still prints exactly is accepted with its exact cents.
  const fine = 5_000_000_000_000_001
  assert.equal(formatAmount(fine / 100), exactText(fine))
  const accepted = previewOf(tape, exactText(fine))
  assert.equal(accepted.totalCents, fine)
  assert.equal(accepted.totalText, exactText(fine))

  // Each addend prints fine, but the running total lands on a cent that does not.
  const base = 6_000_000_000_000_000
  let addend = -1
  for (let step = 0; step < 400; step += 1) {
    const candidate = 1_100_000_000_000_000 + step
    if (formatAmount((base + candidate) / 100) !== exactText(base + candidate)) {
      addend = candidate
      break
    }
  }
  assert.ok(addend > 0, 'a running total boundary exists')
  assert.equal(previewOf(tape, exactText(base)).totalCents, base)
  assert.equal(previewOf(tape, exactText(addend)).totalCents, addend)
  const running = refusal(tape, `${exactText(base)}\n${exactText(addend)}`)
  assert.deepEqual(lineNumbers(running), [2], 'the running and finishing total are checked')
  const prior = mainTape([{ value: base / 100, op: '+' }])
  assert.deepEqual(lineNumbers(refusal(prior, exactText(addend))), [1], "the tape's current entries count")

  // Safe integers that add up past the safe range never append.
  const overflow = refusal(tape, `${exactText(5_000_000_000_000_000)}\n${exactText(5_000_000_000_000_000)}`)
  assert.deepEqual(lineNumbers(overflow), [2])
})

check('commit appends one undoable step and preserves existing evidence', () => {
  const built = build()
  const before = tapeOf(built.session, built.main)
  const redoEntry = { ...newSession(), seq: 77 } as Session
  const earlier = { ...newSession(), seq: 5 } as Session
  const stacks: HistoryStacks = { past: [earlier], future: [redoEntry] }
  const preview = previewOf(before, '10.00\n10.00\n(2.50)\n0')
  assert.equal(preview.rows.length, 4)

  const done = commitTapePaste(stacks, built.session, preview, clear)
  assert.equal(done.outcome, 'appended')
  const after = tapeOf(done.session, built.main)
  assert.equal(after.entries.length, 6)
  assert.equal(after.entries[0], before.entries[0], 'printed source row is the same object')
  assert.equal(after.entries[1], before.entries[1], 'attributed row is the same object')
  assert.equal(after.entries[0].source, linked)
  assert.equal(after.entries[1].addedBy, 'agent')
  assert.deepEqual(after.entries.slice(2), [
    { value: 10, op: '+' }, { value: 10, op: '+' }, { value: 2.5, op: '-' }, { value: 0, op: '+' }
  ], 'ordinary unlinked manual rows, duplicates kept')
  assert.equal(formatAmount(tapeTotal(after.entries)), '92.00')
  assert.equal(preview.totalText, '92.00')
  assert.equal(after.footing, undefined)
  assert.equal(done.session.footingExceptions, built.session.footingExceptions, 'exceptions are untouched')
  assert.equal(tapeOf(done.session, built.footed), tapeOf(built.session, built.footed), 'footed tape is the same object')
  assert.ok(JSON.stringify(done.session.footingExceptions).includes('250.00'))
  assert.equal(done.session.footingExceptions?.length, 1)
  assert.equal(done.session.pages, built.session.pages)
  assert.equal(done.session.sources, built.session.sources)
  assert.equal(tapeSourceAvailable(done.session, linked), true)

  assert.equal(done.stacks.past.length, 2, 'one undo step for the whole paste')
  assert.equal(done.stacks.past[0], earlier)
  assert.equal(done.stacks.past[1], built.session, 'the step holds the exact prior session')
  assert.equal(tapeOf(done.stacks.past[1], built.main).entries.length, 2, 'undo removes every pasted row')
  assert.deepEqual(done.stacks.future, [], 'a real append clears redo')
  assert.deepEqual(stacks.past, [earlier], 'the caller stacks are not mutated')
  assert.deepEqual(stacks.future, [redoEntry])

  const full = Array.from({ length: HISTORY_LIMIT }, (_, i): Session => ({ ...newSession(), seq: i }))
  const capped = commitTapePaste({ past: full, future: [] }, built.session, preview, clear)
  assert.equal(capped.stacks.past.length, HISTORY_LIMIT)
  assert.equal(capped.stacks.past[0], full[1], 'the oldest step is dropped like every other commit')
  assert.equal(capped.stacks.past[HISTORY_LIMIT - 1], built.session)

  const reopened = parseSession(JSON.parse(JSON.stringify(toSaved(done.session))))
  if (!('session' in reopened)) throw new Error('the saved session did not reopen')
  assert.equal(tapeOf(reopened.session, built.main).entries.length, 6)
  assert.deepEqual(tapeOf(reopened.session, built.main).entries.slice(2), after.entries.slice(2))
  assert.equal(tapeExport(after).total, '92.00')
})

check('stale tapes, repeats, locked tapes and keypad state are refused unchanged', () => {
  const built = build()
  const tape = tapeOf(built.session, built.main)
  const preview = previewOf(tape, '5.00\n6.00')
  const stacks: HistoryStacks = { past: [], future: [{ ...newSession(), seq: 9 } as Session] }
  const refused = (session: Session, keypad: PasteKeypad = clear): string => {
    const result = commitTapePaste(stacks, session, preview, keypad)
    assert.equal(result.session, session)
    assert.equal(result.stacks, stacks)
    return result.outcome
  }

  assert.equal(refused(updateTapeEntry(built.session, built.main, 1, { value: 30 })), 'stale', 'an edited entry')
  assert.equal(refused(pushTapeEntry(built.session, built.main, { value: 1, op: '+' })), 'stale', 'a new entry')
  assert.equal(refused({ ...built.session, tapes: built.session.tapes?.filter((item) => item.id !== built.main) }),
    'stale', 'a missing tape')
  assert.equal(refused(built.session, { buffer: '5', op: '+' }), 'keypad', 'a pending buffer')
  assert.equal(refused(built.session, { buffer: '', op: MULTIPLY }), 'keypad', 'a pending operator')

  const checked = compareTapeToStated(built.session, built.main, '80.00')
  if (!('session' in checked)) throw new Error('fixture could not foot')
  assert.equal(refused(checked.session), 'locked', 'a footed tape at the commit path')
  assert.equal(refusal(tapeOf(checked.session, built.main), '1.00').kind, 'blocked', 'a footed tape at the preview')
  assert.notEqual(pasteBlockReason(tapeOf(checked.session, built.main), clear), null)
  assert.equal(pasteBlockReason(tape, clear), null)
  assert.notEqual(pasteBlockReason(tape, { buffer: '1.', op: '+' }), null)
  assert.notEqual(pasteBlockReason(tape, { buffer: '', op: DIVIDE }), null)
  assert.notEqual(pasteBlockReason(undefined, clear), null)

  // A forged or mismatched preview is not trusted.
  const forgedRows: TapePastePreview = { ...preview, rows: [{ line: 1, text: '1', cents: 1.5 }] }
  assert.equal(commitTapePaste(stacks, built.session, forgedRows, clear).outcome, 'stale')
  const forgedTotal: TapePastePreview = { ...preview, totalCents: preview.totalCents + 1 }
  assert.equal(commitTapePaste(stacks, built.session, forgedTotal, clear).session, built.session)

  // A double submission appends once.
  const first = commitTapePaste(stacks, built.session, preview, clear)
  assert.equal(first.outcome, 'appended')
  const second = commitTapePaste(first.stacks, first.session, preview, clear)
  assert.equal(second.outcome, 'stale')
  assert.equal(second.session, first.session)
  assert.equal(tapeOf(second.session, built.main).entries.length, 4)

  // A note edit does not change the figures, so the preview still applies and the note survives.
  const noted = updateTapeEntry(built.session, built.main, 0, { note: 'Reviewed' })
  const afterNote = commitTapePaste(stacks, noted, preview, clear)
  assert.equal(afterNote.outcome, 'appended')
  assert.equal(tapeOf(afterNote.session, built.main).entries[0].note, 'Reviewed')
  assert.equal(tapeOf(afterNote.session, built.main).entries[0].source, linked)
})

console.log('tape paste: passed')
