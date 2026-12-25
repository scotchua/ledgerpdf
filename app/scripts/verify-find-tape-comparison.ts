import assert from 'node:assert/strict'
import { previewFindTapeComparison, saveFindTapeComparison } from '../src/renderer/src/find-tape-comparison'
import { compareTapeToStated, newSession, samePrintedOccurrence,
  type Session, type TapeEntry, type TapeSource } from '../src/renderer/src/session'

const sha = 'a'.repeat(64)
type Word = { t: string; box: [number, number, number, number]; row: string; rawOccurrenceCount: number }

function source(text: string, box: Word['box'], row: string, page = 'pg_1'): TapeSource {
  return { page, rect: box, text, context: row, fingerprint: sha, sourceIndex: 0 }
}

function fixture(entries: TapeEntry[], words: Word[]): { session: Session; stated: TapeSource;
  pageWords: (path: string, pageIndex: number, expectedSha256: string) => Promise<{ ok: boolean; text: unknown }>;
  reads: () => number } {
  const session: Session = { ...newSession(),
    sources: [{ id: 'src_1', path: '/synthetic/figures.pdf', name: 'figures.pdf', nPages: 1,
      kind: 'pdf', fingerprint: { sha256: sha, size: 100, mtime_ns: 1 }, outline: [] }],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0 }],
    tapes: [{ id: 'tp_1', page: 'pg_1', nx: 0.5, ny: 0.5, entries }] }
  let count = 0
  return { session, stated: source(words[words.length - 1].t, words[words.length - 1].box,
      words[words.length - 1].row),
    pageWords: async (path, pageIndex, expectedSha256) => {
      assert.deepEqual([path, pageIndex, expectedSha256], ['/synthetic/figures.pdf', 0, sha])
      count++
      return { ok: true, text: { pages: [{ source: 'pdf', words }] } }
    },
    reads: () => count }
}

function word(t: string, top: number, row: string): Word {
  return { t, box: [0.1, top, 0.2, top + 0.03], row, rawOccurrenceCount: 1 }
}

async function main(): Promise<void> {
  const support = word('100.00', 0.1, 'Support 100.00')
  const total = word('100.00', 0.3, 'Stated 100.00')
  const positive = fixture([{ value: 100, op: '+', source: source(support.t, support.box, support.row) }],
    [support, total])
  const deps = { pageWords: positive.pageWords, isCurrent: () => true }
  const first = await previewFindTapeComparison(positive.session, 'tp_1', positive.stated, deps)
  assert.ok('preview' in first)
  assert.deepEqual([first.preview.supportCents, first.preview.statedCents, first.preview.varianceCents],
    [10_000, 10_000, 0])
  assert.equal(first.preview.distinctPrintedFigures, 2)
  assert.equal(first.preview.linkedLines[0].row, support.row)
  assert.equal(first.preview.manualLines.length, 0)
  assert.equal(positive.reads(), 1, 'support and stated on the same physical page read once')
  const saved = await saveFindTapeComparison(positive.session, 'tp_1', positive.stated, deps)
  assert.ok('session' in saved)
  assert.equal(saved.session.tapes?.[0].footing?.expectedCents, 10_000)
  assert.equal(saved.session.footingExceptions?.length ?? 0, 0)
  assert.equal(positive.reads(), 2, 'save independently revalidated the page')
  const oldSource = { ...source(support.t, support.box, support.row) }
  delete oldSource.context
  const legacy = fixture([{
    value: 100, op: '+', source: oldSource, addedBy: 'agent', note: 'Saved note'
  }], [support, total])
  const legacySaved = await saveFindTapeComparison(legacy.session, 'tp_1', legacy.stated,
    { pageWords: legacy.pageWords, isCurrent: () => true })
  assert.ok('session' in legacySaved)
  assert.equal(legacy.session.tapes![0].entries[0].source?.context, undefined, 'input is immutable')
  const renewed = legacySaved.session.tapes![0].entries[0]
  assert.deepEqual(renewed.source, { ...oldSource, context: support.row })
  assert.equal(renewed.addedBy, 'agent')
  assert.equal(renewed.note, 'Saved note')
  assert.equal(renewed.op, '+')
  const sameRow = 'Two printed columns 100.00 100.00'
  const adjacent = fixture([
    { value: 100, op: '+', source: source('100.00', [0.1, 0.1, 0.2, 0.13], sameRow) }
  ], [{ ...support, row: sameRow },
    { t: '100.00', box: [0.4, 0.1, 0.5, 0.13], row: sameRow, rawOccurrenceCount: 1 }])
  const sameRowRead = await previewFindTapeComparison(adjacent.session, 'tp_1', adjacent.stated,
    { pageWords: adjacent.pageWords, isCurrent: () => true })
  assert.ok('preview' in sameRowRead)
  assert.equal(sameRowRead.preview.distinctPrintedFigures, 2,
    'distinct columns on the same physical row remain eligible')
  const variance = fixture(positive.session.tapes![0].entries,
    [support, word('75.00', 0.3, 'Stated 75.00')])
  const open = await saveFindTapeComparison(variance.session, 'tp_1', variance.stated,
    { pageWords: variance.pageWords, isCurrent: () => true })
  assert.ok('session' in open)
  assert.equal(open.preview.varianceCents, 2500)
  assert.equal(open.session.footingExceptions?.length, 1)
  assert.equal(open.session.footingExceptions?.[0].page, 'pg_1')

  const plus = word('100.00', 0.1, 'Income 100.00')
  const minus = word('(125.00)', 0.2, 'Expense (125.00)')
  const negTotal = word('(25.00)', 0.3, 'Stated (25.00)')
  const signed = fixture([
    { value: 100, op: '+', source: source(plus.t, plus.box, plus.row) },
    { value: 125, op: '-', source: source(minus.t, minus.box, minus.row) }
  ], [plus, minus, negTotal])
  const negative = await previewFindTapeComparison(signed.session, 'tp_1', signed.stated,
    { pageWords: signed.pageWords, isCurrent: () => true })
  assert.ok('preview' in negative)
  assert.deepEqual([negative.preview.supportCents, negative.preview.statedCents,
    negative.preview.varianceCents], [-2500, -2500, 0])
  assert.equal(negative.preview.linkedLines[1].cents, -12_500)
  const subtractPositive = fixture([
    { value: 200, op: '+', source: source('200.00', [0.1, 0.1, 0.2, 0.13], 'Opening 200.00') },
    { value: 100, op: '-', source: source('100.00', [0.1, 0.2, 0.2, 0.23], 'Less 100.00') }
  ], [word('200.00', 0.1, 'Opening 200.00'), word('100.00', 0.2, 'Less 100.00'),
    word('100.00', 0.3, 'Stated 100.00')])
  const subtraction = await previewFindTapeComparison(subtractPositive.session, 'tp_1', subtractPositive.stated,
    { pageWords: subtractPositive.pageWords, isCurrent: () => true })
  assert.ok('preview' in subtraction)
  assert.equal(subtraction.preview.supportCents, 10_000,
    'subtracting an unsigned printed operand retains 10-key semantics')
  const wrongSign = structuredClone(signed.session)
  wrongSign.tapes![0].entries[1].op = '+'
  assert.ok('error' in await previewFindTapeComparison(wrongSign, 'tp_1', signed.stated,
    { pageWords: signed.pageWords, isCurrent: () => true }))

  const zero = fixture([{ value: 0, op: '+', source: source('0.00', [0.1, 0.1, 0.2, 0.13], 'Zero 0.00') }],
    [word('0.00', 0.1, 'Zero 0.00'), word('0.00', 0.3, 'Total 0.00')])
  const zeroRead = await previewFindTapeComparison(zero.session, 'tp_1', zero.stated,
    { pageWords: zero.pageWords, isCurrent: () => true })
  assert.ok('preview' in zeroRead)
  assert.equal(zeroRead.preview.varianceCents, 0)

  const manual = fixture([
    { value: 100, op: '+', source: source(support.t, support.box, support.row) },
    { value: 2, op: '×' }
  ], [support, word('200.00', 0.3, 'Stated 200.00')])
  const manualRead = await previewFindTapeComparison(manual.session, 'tp_1', manual.stated,
    { pageWords: manual.pageWords, isCurrent: () => true })
  assert.ok('preview' in manualRead)
  assert.equal(manualRead.preview.supportCents, 20_000)
  assert.deepEqual(manualRead.preview.manualLines.map((line) => [line.lineNumber, line.op, line.value]), [[2, '×', 2]])
  assert.equal(manualRead.preview.arithmetic, 'tape-10-key-round-each-step')
  const halfCent = fixture([{ value: 0.005, op: '+' }], [word('0.01', 0.3, 'Stated 0.01')])
  const rounded = await previewFindTapeComparison(halfCent.session, 'tp_1', halfCent.stated,
    { pageWords: halfCent.pageWords, isCurrent: () => true })
  assert.ok('preview' in rounded)
  assert.equal(rounded.preview.supportCents, 1, 'manual 10-key line rounds at the tape step')

  const big = word('90000000000000.00', 0.1, 'Large 90000000000000.00')
  const bigFixture = fixture([{ value: 90_000_000_000_000, op: '+', source: source(big.t, big.box, big.row) }],
    [big, word(big.t, 0.3, 'Stated 90000000000000.00')])
  const exact = await previewFindTapeComparison(bigFixture.session, 'tp_1', bigFixture.stated,
    { pageWords: bigFixture.pageWords, isCurrent: () => true })
  assert.ok('preview' in exact)
  assert.equal(exact.preview.supportCents, 9_000_000_000_000_000)
  assert.equal(exact.preview.supportDecimal, '90000000000000.00')
  const legacyIntegerTape = structuredClone(bigFixture.session)
  legacyIntegerTape.tapes![0].entries.push({ value: 0.01, op: '+' })
  const exactRecorded = compareTapeToStated(legacyIntegerTape, 'tp_1', '90000000000000.01')
  assert.ok('session' in exactRecorded)
  assert.equal(exactRecorded.session.footingExceptions?.length ?? 0, 0,
    'recorded comparison must not lose a cent through dollars-to-cents conversion')
  const beyondSafe = structuredClone(bigFixture.session)
  beyondSafe.tapes![0].entries.push({ value: 100_000_000_000, op: '+' })
  assert.ok('error' in await previewFindTapeComparison(beyondSafe, 'tp_1', bigFixture.stated,
    { pageWords: bigFixture.pageWords, isCurrent: () => true }), 'unsafe aggregate cents refused')

  const longRow = 'Long printed row ' + 'a'.repeat(160) + ' 100.00'
  const longSupport = word('100.00', 0.1, longRow)
  const long = fixture([{ value: 100, op: '+', source: source('100.00', longSupport.box, longRow) }],
    [longSupport, total])
  const longRead = await previewFindTapeComparison(long.session, 'tp_1', long.stated,
    { pageWords: long.pageWords, isCurrent: () => true })
  assert.ok('preview' in longRead)
  const changedLongRow = fixture(long.session.tapes![0].entries,
    [{ ...longSupport, row: longRow.slice(0, 155) + 'different' + longRow.slice(164) }, total])
  assert.ok('error' in await previewFindTapeComparison(changedLongRow.session, 'tp_1', long.stated,
    { pageWords: changedLongRow.pageWords, isCurrent: () => true }),
    'a changed row after the old 150-character caption limit is refused')
  const unboundedRow = fixture(long.session.tapes![0].entries,
    [{ ...longSupport, row: 'x'.repeat(2000) }, total])
  assert.ok('error' in await previewFindTapeComparison(unboundedRow.session, 'tp_1', long.stated,
    { pageWords: unboundedRow.pageWords, isCurrent: () => true }),
    'an overlong printed row is not processed as evidence')

  const alias = structuredClone(positive.session)
  alias.pages.push({ id: 'pg_2', source: 'src_1', index: 0, rotate: 0 })
  alias.tapes![0].entries.push({ value: 100, op: '+', source: source(support.t, support.box, support.row, 'pg_2') })
  assert.ok('error' in await previewFindTapeComparison(alias, 'tp_1', positive.stated,
    { pageWords: positive.pageWords, isCurrent: () => true }), 'alias import double count refused')
  const rotatedAlias = structuredClone(positive.session)
  rotatedAlias.pages.push({ id: 'pg_2', source: 'src_1', index: 0, rotate: 90 })
  rotatedAlias.tapes![0].entries.push({ value: 100, op: '+', source: {
    ...source(support.t, [0.87, 0.1, 0.9, 0.2], support.row, 'pg_2')
  } })
  assert.ok('error' in await previewFindTapeComparison(rotatedAlias, 'tp_1', positive.stated,
    { pageWords: positive.pageWords, isCurrent: () => true }),
    'the same imported source occurrence rotated on an alias page is still duplicate')
  const slightlyRoundedRotation = source(support.t, [0.870011, 0.1, 0.9, 0.2], support.row, 'pg_2')
  assert.ok(samePrintedOccurrence(source(support.t, support.box, support.row), slightlyRoundedRotation, rotatedAlias.pages),
    'five-decimal transformed alias differs just beyond the original 1e-5 tolerance')
  rotatedAlias.tapes![0].entries[1].source = slightlyRoundedRotation
  assert.ok('error' in await previewFindTapeComparison(rotatedAlias, 'tp_1', positive.stated,
    { pageWords: positive.pageWords, isCurrent: () => true }),
    'the rounded rotated alias still cannot double-count a printed occurrence')
  const slightlyRoundedZeroTurn = source(support.t, [0.100011, 0.1, 0.2, 0.13], support.row, 'pg_2')
  assert.ok(samePrintedOccurrence(source(support.t, support.box, support.row), slightlyRoundedZeroTurn, rotatedAlias.pages),
    'a zero-turn alias also receives the bounded alias tolerance')
  assert.ok(!samePrintedOccurrence(source(support.t, support.box, support.row),
    { ...slightlyRoundedZeroTurn, page: 'pg_1' }, rotatedAlias.pages), 'same-page direct identity remains strict')
  assert.ok(!samePrintedOccurrence(source(support.t, support.box, support.row),
    { ...slightlyRoundedZeroTurn, text: 'different' }, rotatedAlias.pages), 'alias needs the same native text')
  assert.ok(!samePrintedOccurrence(source(support.t, support.box, support.row),
    source(support.t, [0.1, 0.14, 0.2, 0.17], support.row, 'pg_2'), rotatedAlias.pages),
    'a separate nearby printed row is not collapsed into the alias')
  assert.ok('error' in await previewFindTapeComparison(positive.session, 'tp_1',
    source(support.t, support.box, support.row), deps), 'stated reusing addend refused')

  const stale = structuredClone(positive.session)
  stale.sources[0].fingerprint!.sha256 = 'b'.repeat(64)
  assert.ok('error' in await previewFindTapeComparison(stale, 'tp_1', positive.stated, deps))
  let live = true
  const aborted = await saveFindTapeComparison(positive.session, 'tp_1', positive.stated, {
    isCurrent: () => live,
    pageWords: async () => { live = false; return { ok: true,
      text: { pages: [{ source: 'pdf', words: [support, total] }] } } }
  })
  assert.ok('error' in aborted)
  const twoPages = structuredClone(positive.session)
  twoPages.sources[0].nPages = 2
  twoPages.pages.push({ id: 'pg_2', source: 'src_1', index: 1, rotate: 0 })
  const twoPageStated = { ...positive.stated, page: 'pg_2', sourceIndex: 1 }
  const pageCalls: number[] = []
  const twoPageRead = await previewFindTapeComparison(twoPages, 'tp_1', twoPageStated, {
    isCurrent: () => true,
    pageWords: async (_path, pageIndex) => {
      pageCalls.push(pageIndex)
      return { ok: true, text: { pages: [{ source: 'pdf', words: pageIndex === 0 ? [support] : [total] }] } }
    }
  })
  assert.ok('preview' in twoPageRead)
  assert.deepEqual(pageCalls, [0, 1], 'distinct physical pages read separately and in tape order')
  let stillCurrent = true
  const stoppedCalls: number[] = []
  const stopped = await saveFindTapeComparison(twoPages, 'tp_1', twoPageStated, {
    isCurrent: () => stillCurrent,
    pageWords: async (_path, pageIndex) => {
      stoppedCalls.push(pageIndex)
      stillCurrent = false
      return { ok: true, text: { pages: [{ source: 'pdf', words: [support] }] } }
    }
  })
  assert.ok('error' in stopped)
  assert.deepEqual(stoppedCalls, [0], 'stale binder must stop before the next page read')
  const abort = new AbortController()
  const abortCalls: number[] = []
  const cancelled = await saveFindTapeComparison(twoPages, 'tp_1', twoPageStated, {
    isCurrent: () => true, signal: abort.signal,
    pageWords: async (_path, pageIndex) => {
      abortCalls.push(pageIndex)
      abort.abort()
      return { ok: true, text: { pages: [{ source: 'pdf', words: [support] }] } }
    }
  })
  assert.ok('error' in cancelled)
  assert.deepEqual(abortCalls, [0], 'abort must stop before the next page read')
  const changedRow = fixture(positive.session.tapes![0].entries, [support, { ...total, row: 'Different row' }])
  assert.ok('error' in await previewFindTapeComparison(changedRow.session, 'tp_1', positive.stated,
    { pageWords: changedRow.pageWords, isCurrent: () => true }))
  const changedGeometry = fixture(positive.session.tapes![0].entries,
    [{ ...support, box: [0.11, 0.1, 0.21, 0.13] }, total])
  assert.ok('error' in await previewFindTapeComparison(changedGeometry.session, 'tp_1', positive.stated,
    { pageWords: changedGeometry.pageWords, isCurrent: () => true }))
  const ambiguous = fixture(positive.session.tapes![0].entries, [support, { ...support }, total])
  assert.ok('error' in await previewFindTapeComparison(ambiguous.session, 'tp_1', positive.stated,
    { pageWords: ambiguous.pageWords, isCurrent: () => true }))
  const opaque = fixture(positive.session.tapes![0].entries,
    [{ ...support, rawOccurrenceCount: 2 }, total])
  assert.ok('error' in await previewFindTapeComparison(opaque.session, 'tp_1', positive.stated,
    { pageWords: opaque.pageWords, isCurrent: () => true }))
  console.log('PASS Find tape comparison: exact cents, signed/zero, manual 10-key, fresh origins and duplicates')
}

main().catch((error) => { console.error(error); process.exitCode = 1 })
