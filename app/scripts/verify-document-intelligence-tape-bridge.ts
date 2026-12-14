/**
 * Behavioral regression checks for the Document Intelligence native tape bridge.
 *
 * Run from app/:
 *   npx esbuild scripts/verify-document-intelligence-tape-bridge.ts --bundle --platform=node \
 *     --format=cjs --outfile=out/verify-document-intelligence-tape-bridge.cjs --log-level=warning \
 *     && node out/verify-document-intelligence-tape-bridge.cjs
 *
 * Pure session-model checks: no GUI, no engine process, no network, no files.
 */
import assert from 'node:assert/strict'
import {
  appendCellsToSessionTape,
  centsToNativeTapeLine,
  createSessionTapeFromTableColumns,
  parseExactCents,
  resolveCellTapeSource,
  type ExtractedCellInput
} from '../src/renderer/src/components/DocumentIntelligence/tape-bridge'
import {
  addTape,
  compareTapeToStated,
  tapeSourceAvailable,
  type Session,
  type SourceDoc,
  type Tape,
  type TapeSource
} from '../src/renderer/src/session'
import { followUpFootingException, isFootingOpen } from '../src/renderer/src/footing-exceptions'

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

const SHA_A = 'a'.repeat(64)
const SHA_B = 'b'.repeat(64)
const SHA_UNRELATED = 'e'.repeat(64)
const SHA_BINDER = 'c'.repeat(64)
const SHA_ORIGINAL = 'd'.repeat(64)
const BOX_1: [number, number, number, number] = [0.6, 0.2, 0.7, 0.22]
const BOX_2: [number, number, number, number] = [0.6, 0.25, 0.7, 0.27]
const BOX_3: [number, number, number, number] = [0.6, 0.3, 0.7, 0.32]
const BOX_T: [number, number, number, number] = [0.6, 0.4, 0.7, 0.42]

function pdf(id: string, sha: string, nPages: number, kind: SourceDoc['kind'] = 'pdf'): SourceDoc {
  return { id, path: `${id}.pdf`, name: `${id}.pdf`, nPages, kind, fingerprint: { sha256: sha, size: 1, mtime_ns: 0 }, outline: [] }
}

/** Two unrelated inputs: A (pages 0 and 1, page 1 turned 90 degrees) and B (page 2). */
function baseSession(): Session {
  return {
    formatVersion: 14,
    sources: [pdf('srcA', SHA_A, 3), pdf('srcB', SHA_B, 3)],
    pages: [
      { id: 'pA0', source: 'srcA', index: 0, rotate: 0 },
      { id: 'pA1', source: 'srcA', index: 1, rotate: 90 },
      { id: 'pB2', source: 'srcB', index: 2, rotate: 0 }
    ],
    seq: 10
  }
}

/** A reopened binder: one page with an older origin, one with none, one whose origin is these bytes. */
function reopenedSession(): Session {
  return {
    formatVersion: 14,
    sources: [pdf('binder', SHA_BINDER, 3)],
    pages: [
      { id: 'r0', source: 'binder', index: 0, rotate: 0, evidenceOrigin: { fingerprint: SHA_ORIGINAL, sourceIndex: 0 } },
      { id: 'r1', source: 'binder', index: 1, rotate: 0 },
      { id: 'r2', source: 'binder', index: 2, rotate: 0, evidenceOrigin: { fingerprint: SHA_BINDER, sourceIndex: 2 } }
    ],
    seq: 10
  }
}

function cell(row: number, col: number, text: string, ref?: ExtractedCellInput['sourceRef'], extra: Partial<ExtractedCellInput> = {}): ExtractedCellInput {
  return { row, col, text, ...(ref !== undefined ? { sourceRef: ref } : {}), ...extra }
}
function ref(sha: string | undefined, pageIndex: number, box: unknown, provenance?: string): ExtractedCellInput['sourceRef'] {
  return { ...(sha !== undefined ? { fileSha256: sha } : {}), pageIndex, box: box as [number, number, number, number],
    ...(provenance !== undefined ? { provenance } : {}) }
}
function label(row: number, text: string): ExtractedCellInput {
  return cell(row, 0, text)
}
function tapeOf(session: Session, id: string): Tape {
  const tape = session.tapes?.find((t) => t.id === id)
  assert.ok(tape, `tape ${id} exists`)
  return tape
}
function near(actual: readonly number[], expected: readonly number[]): void {
  assert.equal(actual.length, expected.length)
  actual.forEach((value, i) => assert.ok(Math.abs(value - expected[i]) < 1e-12, `${actual} vs ${expected}`))
}
function linked(session: Session, active: string, c: ExtractedCellInput): TapeSource | undefined {
  const cents = parseExactCents(c.text)
  assert.notEqual(cents, null)
  const result = resolveCellTapeSource(session, active, c, cents as number)
  return result.status === 'linked' ? result.source : undefined
}

// --------------------------------------------------------- parseExactCents

check('malformed groupings and inner spaces are refused', () => {
  for (const text of ['1 2.00', '1,2.00', '12,34.00', '1,234,56', '0,123', ',123', '1,,234.00', '1,234 .00',
    '1 234.00', '1.234,56', '1,234.', '1.', '.', '1.2.3']) {
    assert.equal(parseExactCents(text), null, text)
  }
})

check('sign conflicts and ambiguous CR/DR are refused', () => {
  for (const text of ['(-100.00)', '-100.00-', '(100.00)-', '-(100.00)', '--100.00', '$-(100.00)', '-$-100.00',
    '(100.00', '100.00)', '−(5.00)', '100.00 CR', '100.00CR', '100.00 DR', 'CR 100.00', '(100.00) CR', '+100.00']) {
    assert.equal(parseExactCents(text), null, text)
  }
})

check('overflow and cent loss are refused', () => {
  for (const text of ['1.005', '0.001', '12.345', '99,999,999,999,999,999.00', '1' + '0'.repeat(30),
    '90,071,992,547,409.92']) {
    assert.equal(parseExactCents(text), null, text)
  }
  // At the top of the range, anything accepted must replay through the native tape value.
  for (const text of ['90,071,992,547,409.91', '22,517,998,136,852.47', '9999999999999.99']) {
    const cents = parseExactCents(text)
    if (cents !== null) assert.equal(Math.round((Math.abs(cents) / 100) * 100), Math.abs(cents), text)
  }
  assert.equal(centsToNativeTapeLine(Number.MAX_SAFE_INTEGER + 1), null)
  assert.equal(centsToNativeTapeLine(1.5), null)
  assert.deepEqual(centsToNativeTapeLine(-25000), { value: 250, op: '-' })
})

check('conventional figures keep their exact signed cents', () => {
  const cases: Array<[string, number]> = [
    ['1,234.56', 123456], ['12,345,678.90', 1234567890], ['1,000', 100000], ['250', 25000], ['250.5', 25050],
    ['.75', 75], ['0.00', 0], ['$1,234.56', 123456], ['$ 1,234.56', 123456], ['£1,234.56', 123456],
    ['(1,234.56)', -123456], ['( 1,234.56 )', -123456], ['($1,234.56)', -123456], ['$(1,234.56)', -123456],
    ['-1,234.56', -123456], ['-$1,234.56', -123456], ['$-1,234.56', -123456], ['1,234.56-', -123456],
    ['1,234.56 -', -123456], ['−1,234.56', -123456], ['1,234.56−', -123456], ['–250.00', -25000],
    ['＄1,234.56', 123456], ['$ 1,234.56', 123456], [' (250.00) ', -25000], ['  250.00  ', 25000]
  ]
  for (const [text, cents] of cases) assert.equal(parseExactCents(text), cents, text)
  assert.ok(Object.is(parseExactCents('(0.00)'), 0), 'negative zero is normalized')
  for (const text of ['', '   ', '-', '—', '–', '--', 'n/a', 'USD']) assert.equal(parseExactCents(text), null, text)
})

// ------------------------------------------------------ source resolution

check('exact cell SHA and page index link to that page, not the active page', () => {
  const s = baseSession()
  const onB = linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_B, 2, BOX_1)))
  assert.ok(onB)
  assert.deepEqual(onB, { page: 'pB2', rect: BOX_1, text: '250.00', sourceIndex: 2, fingerprint: SHA_B })
  assert.ok(tapeSourceAvailable(s, onB))
})

check('equal amounts from an unrelated file never borrow the active page', () => {
  const s = baseSession()
  // The active page also prints 250.00, but the cell came from bytes not in the binder.
  assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_UNRELATED, 0, BOX_1))), undefined)
  // Right file, page index with no binder page.
  assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 2, BOX_1))), undefined)
  // Right page index, other file.
  assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_B, 0, BOX_1))), undefined)
})

check('wrong, missing or non-canonical digests stay manual', () => {
  const s = baseSession()
  for (const sha of [undefined, '', 'A'.repeat(64), SHA_A.slice(1), `${SHA_A}0`, 'g'.repeat(64), ` ${SHA_A}`]) {
    const c = cell(1, 1, '250.00', ref(sha, 0, BOX_1))
    assert.equal(resolveCellTapeSource(s, 'pA0', c, 25000).status, 'manual', String(sha))
  }
  for (const pageIndex of [-1, 0.5, Number.NaN]) {
    assert.equal(resolveCellTapeSource(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, pageIndex, BOX_1)), 25000).status, 'manual')
  }
})

check('only a valid normalized rect links; nothing is clamped', () => {
  const s = baseSession()
  for (const box of [[0.7, 0.2, 0.6, 0.22], [0.6, 0.2, 0.6, 0.22], [-0.01, 0.2, 0.7, 0.22], [0.6, 0.2, 1.2, 0.22],
    [0.6, 0.2, 0.7], [0.6, 0.2, 0.7, Number.NaN], ['0.6', '0.2', '0.7', '0.22'], null]) {
    assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, box))), undefined, JSON.stringify(box))
  }
})

check('engine IR boxes gain the binder page user rotation', () => {
  const s = baseSession()
  const source = linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 1, [0.1, 0.2, 0.3, 0.25])))
  assert.ok(source)
  assert.equal(source.page, 'pA1')
  // printed-figures.ts / rotateVisual at 90 degrees: (x, y) -> (1 - y, x)
  near(source.rect, [0.75, 0.1, 0.8, 0.3])
  const odd = { ...s, pages: s.pages.map((p) => (p.id === 'pA1' ? { ...p, rotate: 45 } : p)) }
  assert.equal(linked(odd, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 1, [0.1, 0.2, 0.3, 0.25]))), undefined)
})

check('duplicated origins prefer the exact active page and are otherwise ambiguous', () => {
  const s = baseSession()
  s.pages.push({ id: 'pA0dup', source: 'srcA', index: 0, rotate: 180 })
  const c = cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1))
  assert.equal(resolveCellTapeSource(s, 'pB2', c, 25000).status, 'manual')
  assert.deepEqual(resolveCellTapeSource(s, 'pB2', c, 25000), { status: 'manual', reason: 'ambiguous-page' })
  assert.equal(linked(s, 'pA0', c)?.page, 'pA0')
  const dup = linked(s, 'pA0dup', c)
  assert.equal(dup?.page, 'pA0dup')
  near(dup!.rect, [0.30000000000000004, 0.78, 0.4, 0.8])
  // The same bytes imported as a second source are just as ambiguous.
  const twice = baseSession()
  twice.sources.push(pdf('srcA2', SHA_A, 3))
  twice.pages.push({ id: 'pA2x', source: 'srcA2', index: 0, rotate: 0 })
  assert.deepEqual(resolveCellTapeSource(twice, 'pB2', c, 25000), { status: 'manual', reason: 'ambiguous-page' })
  assert.equal(linked(twice, 'pA2x', c)?.page, 'pA2x')
})

check('reopened binders verify against tapeSourceIdentity and the displayed bytes', () => {
  const s = reopenedSession()
  // Current binder bytes, but the page's recorded origin is older bytes.
  assert.equal(linked(s, 'r0', cell(1, 1, '250.00', ref(SHA_BINDER, 0, BOX_1))), undefined)
  // The recorded origin bytes: their frame no longer maps to this page (rotation was baked in).
  assert.equal(linked(s, 'r0', cell(1, 1, '250.00', ref(SHA_ORIGINAL, 0, BOX_1))), undefined)
  // No recorded origin: never fall back to the cell's own claim.
  assert.equal(linked(s, 'r1', cell(1, 1, '250.00', ref(SHA_BINDER, 1, BOX_1))), undefined)
  // Origin recorded as these very bytes and this page: verified.
  const ok = linked(s, 'r0', cell(1, 1, '250.00', ref(SHA_BINDER, 2, BOX_1)))
  assert.deepEqual(ok, { page: 'r2', rect: BOX_1, text: '250.00', sourceIndex: 2, fingerprint: SHA_BINDER })
  assert.ok(tapeSourceAvailable(s, ok!))
})

check('OCR, inferred, image and non-printed tokens stay manual', () => {
  const s = baseSession()
  assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1, 'ocr'))), undefined)
  assert.equal(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1, 'inferred'))), undefined)
  assert.ok(linked(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1, 'extracted'))))
  const image = { ...s, sources: s.sources.map((src) => (src.id === 'srcA' ? { ...src, kind: 'image' as const } : src)) }
  assert.equal(linked(image, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1))), undefined)
  // Readable amount, but not one printed token the picker would accept.
  assert.equal(linked(s, 'pA0', cell(1, 1, '$ 250.00', ref(SHA_A, 0, BOX_1))), undefined)
  // Token whose cents differ from what the tape will record.
  assert.equal(resolveCellTapeSource(s, 'pA0', cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1)), 25001).status, 'manual')
})

// ------------------------------------------------------------ create tapes

function table(totalText: string, totalRef: ExtractedCellInput['sourceRef']): ExtractedCellInput[] {
  return [
    cell(0, 0, 'Account', undefined, { isHeader: true }), cell(0, 1, 'Amount', undefined, { isHeader: true }),
    label(1, 'Rent'), cell(1, 1, '1,000.00', ref(SHA_A, 0, BOX_1)),
    label(2, 'Repairs'), cell(2, 1, '500.00', ref(SHA_UNRELATED, 0, BOX_2)),
    label(3, 'Malformed'), cell(3, 1, '1 2.00', ref(SHA_A, 0, BOX_3)),
    label(4, 'Total'), cell(4, 1, totalText, totalRef, { rowRole: 'grand_total' })
  ]
}

check('create links verified lines, keeps unverified ones manual and records the $250 open exception', () => {
  const s = baseSession()
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Expenses', cells: table('1,750.00', ref(SHA_A, 0, BOX_T)), selectedCols: [1] })
  assert.equal(res.addedEntries, 2)
  assert.equal(res.linkedEntries, 1)
  assert.equal(res.statedTotalRaw, '1,750.00')
  assert.equal(res.statedSourceLinked, true)
  assert.equal(res.footingError, undefined)
  const tape = tapeOf(res.session, res.tapeId)
  assert.deepEqual(tape.entries.map((e) => [e.value, e.op, e.note]), [[1000, '+', 'Rent'], [500, '+', 'Repairs']])
  assert.deepEqual(tape.entries[0].source, { page: 'pA0', rect: BOX_1, text: '1,000.00', sourceIndex: 0, fingerprint: SHA_A })
  assert.equal(tape.entries[1].source, undefined)
  assert.equal(tape.footing?.expectedCents, 175000)
  assert.deepEqual(tape.footing?.statedSource, { page: 'pA0', rect: BOX_T, text: '1,750.00', sourceIndex: 0, fingerprint: SHA_A })
  const open = (res.session.footingExceptions ?? []).filter((fx) => fx.tapeId === res.tapeId)
  assert.equal(open.length, 1)
  assert.ok(isFootingOpen(open[0]))
  assert.match(open[0].detail, /250\.00/)
})

check('a stated total with a wrong digest is still compared, manually, and $250 stays open', () => {
  const s = baseSession()
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Expenses', cells: table('1,750.00', ref('A'.repeat(64), 0, BOX_T)), selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.equal(res.statedSourceLinked, false)
  assert.equal(tape.footing?.expectedCents, 175000)
  assert.equal(tape.footing?.statedSource, undefined)
  const open = (res.session.footingExceptions ?? []).filter((fx) => fx.tapeId === res.tapeId && isFootingOpen(fx))
  assert.equal(open.length, 1)
  assert.match(open[0].detail, /250\.00/)
})

check('a stated total equal to a figure on an unrelated page never links to the active page', () => {
  const s = baseSession()
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Expenses', cells: table('1,750.00', ref(SHA_UNRELATED, 0, BOX_T)), selectedCols: [1] })
  assert.equal(tapeOf(res.session, res.tapeId).footing?.statedSource, undefined)
  const other = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Expenses', cells: table('1,750.00', ref(SHA_B, 2, BOX_T)), selectedCols: [1] })
  assert.equal(tapeOf(other.session, other.tapeId).footing?.statedSource?.page, 'pB2')
})

check('a stated total that reuses an addend occurrence is kept without its link', () => {
  const s = baseSession()
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Expenses', cells: table('1,750.00', ref(SHA_A, 0, BOX_1)), selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.equal(tape.footing?.expectedCents, 175000)
  assert.equal(tape.footing?.statedSource, undefined)
  assert.equal((res.session.footingExceptions ?? []).filter((fx) => fx.tapeId === res.tapeId && isFootingOpen(fx)).length, 1)
})

check('a parenthesized stated total keeps its sign', () => {
  const s = baseSession()
  const cells = [label(1, 'Loss'), cell(1, 1, '(1,000.00)', ref(SHA_A, 0, BOX_1)), label(2, 'Total'), cell(2, 1, '(1,000.00)', ref(SHA_A, 0, BOX_T), { rowRole: 'grand_total' })]
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Loss', cells, selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.deepEqual([tape.entries[0].value, tape.entries[0].op], [1000, '-'])
  assert.equal(tape.footing?.expectedCents, -100000)
  assert.equal(res.statedSourceLinked, true)
  assert.equal(res.session.footingExceptions, undefined)
})

check('two lines claiming one printed occurrence keep only the first link', () => {
  const s = baseSession()
  const cells = [label(1, 'A'), cell(1, 1, '100.00', ref(SHA_A, 0, BOX_1)), label(2, 'B'), cell(2, 1, '100.00', ref(SHA_A, 0, BOX_1)),
    label(3, 'Total'), cell(3, 1, '200.00', undefined, { rowRole: 'grand_total' })]
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Dup', cells, selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.ok(tape.entries[0].source)
  assert.equal(tape.entries[1].source, undefined)
  assert.equal(res.footingError, undefined)
  assert.equal(tape.footing?.expectedCents, 20000)
})

check('several total rows are never summed or keyed as addends', () => {
  const s = baseSession()
  const cells = [label(1, 'A'), cell(1, 1, '100.00'), cell(1, 2, '50.00'), label(2, 'Total'),
    cell(2, 1, '100.00', undefined, { rowRole: 'grand_total' }), cell(2, 2, '50.00', undefined, { rowRole: 'grand_total' })]
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Two', cells, selectedCols: [1, 2] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.deepEqual(tape.entries.map((e) => e.value), [100, 50])
  assert.equal(tape.footing, undefined)
  assert.equal(res.statedTotalRaw, null)
  assert.ok(res.footingError)
})

check('subtotal rows are skipped even when labelled Total', () => {
  const s = baseSession()
  const cells = [label(1, 'A'), cell(1, 1, '100.00'), label(2, 'Total current'), cell(2, 1, '100.00', undefined, { rowRole: 'subtotal' })]
  const res = createSessionTapeFromTableColumns(s, { pageId: 'pA0', title: 'Sub', cells, selectedCols: [1] })
  assert.equal(tapeOf(res.session, res.tapeId).footing, undefined)
  assert.equal(res.addedEntries, 1)
})

check('an unknown target page is refused before any change', () => {
  const s = baseSession()
  assert.throws(() => createSessionTapeFromTableColumns(s, { pageId: 'missing', title: 'X', cells: table('1,750.00', undefined), selectedCols: [1] }))
})

// -------------------------------------------- existing links and exceptions

function sessionWithHistory(): { session: Session; openTape: string; footedTape: string } {
  let s = baseSession()
  const existing: TapeSource = { page: 'pA0', rect: BOX_2, text: '40.00', sourceIndex: 0, fingerprint: SHA_A }
  const open = addTape(s, { page: 'pA0', nx: 0.5, ny: 0.5, title: 'Open', entries: [{ value: 40, op: '+', note: 'Old', source: existing }] })
  s = open.session
  const footed = addTape(s, { page: 'pA0', nx: 0.5, ny: 0.6, title: 'Footed', entries: [{ value: 100, op: '+' }] })
  s = footed.session
  const compared = compareTapeToStated(s, footed.id, '350.00')
  assert.ok('session' in compared)
  s = compared.session
  const fx = s.footingExceptions![0]
  const followed = followUpFootingException(s, fx.id, 'Asked client for the $250 invoice.', 'SE')
  assert.ok('session' in followed)
  return { session: followed.session, openTape: open.id, footedTape: footed.id }
}

check('create preserves every existing tape, link and the open $250 exception', () => {
  const { session } = sessionWithHistory()
  const before = structuredClone(session)
  const res = createSessionTapeFromTableColumns(session, { pageId: 'pB2', title: 'New', cells: table('1,500.00', ref(SHA_A, 0, BOX_T)), selectedCols: [1] })
  assert.deepEqual(session, before, 'input session is not mutated')
  assert.deepEqual(res.session.tapes!.slice(0, 2), before.tapes)
  assert.deepEqual(res.session.footingExceptions, before.footingExceptions)
  const old = res.session.footingExceptions![0]
  assert.ok(isFootingOpen(old))
  assert.match(old.detail, /250\.00/)
  assert.equal(old.followUps.length, 1)
  // The new tape on pB2 still links its line to pA0, where the figure is printed.
  assert.equal(tapeOf(res.session, res.tapeId).entries[0].source?.page, 'pA0')
})

check('append links only verified figures and preserves old lines', () => {
  const { session, openTape } = sessionWithHistory()
  const before = structuredClone(session)
  const res = appendCellsToSessionTape(session, openTape, 'pA0', [
    cell(5, 1, '250.00', ref(SHA_B, 2, BOX_1)),
    cell(6, 1, '250.00', ref(SHA_UNRELATED, 0, BOX_1)),
    cell(7, 1, '1 2.00', ref(SHA_A, 0, BOX_3)),
    cell(8, 1, '1,2.00', ref(SHA_A, 0, BOX_3)),
    cell(9, 1, '40.00', ref(SHA_A, 0, BOX_2)),
    cell(10, 1, '(5.00)', ref(SHA_A, 0, BOX_3))
  ])
  assert.deepEqual(session, before)
  assert.equal(res.addedEntries, 4)
  assert.equal(res.linkedEntries, 2)
  assert.equal(res.error, undefined)
  const tape = tapeOf(res.session, openTape)
  assert.deepEqual(tape.entries[0], before.tapes![0].entries[0])
  assert.deepEqual(tape.entries.map((e) => [e.value, e.op]), [[40, '+'], [250, '+'], [250, '+'], [40, '+'], [5, '-']])
  assert.equal(tape.entries[1].source?.page, 'pB2')
  assert.equal(tape.entries[2].source, undefined)
  assert.equal(tape.entries[3].source, undefined, 'an occurrence already on the tape is not claimed twice')
  assert.equal(tape.entries[4].source?.page, 'pA0')
  assert.deepEqual(res.session.footingExceptions, before.footingExceptions)
  assert.deepEqual(res.session.tapes![1], before.tapes![1])
})

check('append to a footed tape is refused, reported and leaves $250 open', () => {
  const { session, footedTape } = sessionWithHistory()
  const res = appendCellsToSessionTape(session, footedTape, 'pA0', [cell(1, 1, '250.00', ref(SHA_A, 0, BOX_1))])
  assert.equal(res.session, session)
  assert.equal(res.addedEntries, 0)
  assert.ok(res.error)
  const fx = res.session.footingExceptions![0]
  assert.ok(isFootingOpen(fx))
  assert.match(fx.detail, /250\.00/)
  const missing = appendCellsToSessionTape(session, 'tp_missing', 'pA0', [cell(1, 1, '250.00')])
  assert.equal(missing.session, session)
  assert.equal(missing.addedEntries, 0)
})

check('append resolves ambiguous origins without guessing', () => {
  const { session, openTape } = sessionWithHistory()
  const dup: Session = { ...session, pages: [...session.pages, { id: 'pA0dup', source: 'srcA', index: 0, rotate: 0 }] }
  const c = cell(1, 1, '250.00', ref(SHA_A, 0, BOX_3))
  const fromOther = appendCellsToSessionTape(dup, openTape, 'pB2', [c])
  assert.equal(tapeOf(fromOther.session, openTape).entries.at(-1)?.source, undefined)
  const fromActive = appendCellsToSessionTape(dup, openTape, 'pA0dup', [c])
  assert.equal(tapeOf(fromActive.session, openTape).entries.at(-1)?.source?.page, 'pA0dup')
})

if (failures) {
  console.error(`Document Intelligence tape bridge: ${failures} failed, ${passed} passed`)
  process.exit(1)
}
console.log(`Document Intelligence tape bridge checks passed (${passed})`)
