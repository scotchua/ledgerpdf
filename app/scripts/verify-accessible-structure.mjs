// A11Y-02 desktop: headings and tables described in Send-out readiness reach the
// engine's accessible_meta contract, and every bad, stale or unsupported entry is
// refused instead of dropped or reassigned. Headless: synthetic values only, no GUI,
// network, real data or external send.
//
// Run from app/:
//   npx esbuild scripts/verify-accessible-structure.mjs --bundle --packages=external --platform=node \
//     --format=esm --jsx=automatic --outfile=out/verify-accessible-structure.mjs --log-level=warning \
//     && node out/verify-accessible-structure.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRef, createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  STRUCTURE_LIMITS,
  accessibleChoiceWithStructure,
  addHeadingDraft,
  addTableDraft,
  buildAccessibleStructure,
  confirmStructureDrafts,
  emptyStructureDrafts,
  parsePageNumber,
  parseTablePaste,
  removeStructureDraft,
  structureContextFor,
  structureReport,
  updateHeadingDraft,
  updateTableDraft
} from '../src/renderer/src/accessible-structure'
import { AccessibleStructureEditor } from '../src/renderer/src/components/AccessibleStructureEditor'
import { SendOutPreflight, accessibleExportMeta } from '../src/renderer/src/components/SendOutPreflight'
import { newSession, toExportSpec } from '../src/renderer/src/session'
import { reviewSnapshot } from '../src/renderer/src/review'

const read = (relative) => readFileSync(new URL(relative, import.meta.url), 'utf8')
const EM_DASH = String.fromCharCode(0x2014)

// ------------------------------------------------------------------ helpers

const CTX = { key: 'K1', pageCount: 5 }
const heading = (over = {}) => ({ id: 'h1', page: '1', level: '1', text: 'Lead Sheet A-1', ...over })
const table = (over = {}) => ({
  id: 't1', page: '1', caption: '', paste: 'Account\tCurrent Year\nCash\t$12,345.00', ...over
})
const drafts = (headings = [], tables = [], stamp = 'K1') => ({ stamp, seq: 100, headings, tables })
const build = (d, context = CTX) => buildAccessibleStructure(d, context)
const invalid = (d, pattern, context = CTX, label = '') => {
  const result = build(d, context)
  assert.equal(result.status, 'invalid', label || `expected a refusal for ${pattern}`)
  assert.ok(result.issues.some((issue) => pattern.test(issue.message)),
    `${label} ${pattern} not in ${JSON.stringify(result.issues.map((issue) => issue.message))}`)
  return result
}

// --------------------------------------------------------------- page numbers

assert.equal(parsePageNumber('3'), 3)
assert.equal(parsePageNumber(' 3 '), 3)
assert.equal(parsePageNumber('1234567'), 1234567)
for (const bad of ['', ' ', '0', '03', '-1', '+1', '1.5', '1e2', 'x', '3rd', '1 2', '٣', '12345678']) {
  assert.equal(parsePageNumber(bad), null, `page ${JSON.stringify(bad)} is not a one-based whole number`)
}

// ------------------------------------------------------------ tab-separated paste

{
  const parsed = parseTablePaste('Account\tCurrent Year\tPrior Year\r\nCash\t$12,345.00\t($10,000.00)\r\n' +
    'Loan\t-$5.00\t+7\r\nCalc\t=SUM(B2:B3)\t\'1\r\n\r\n  \t \r\n')
  assert.equal(parsed.ok, true)
  assert.deepEqual(parsed.headers, ['Account', 'Current Year', 'Prior Year'])
  assert.deepEqual(parsed.rows, [
    ['Cash', '$12,345.00', '($10,000.00)'],
    ['Loan', '-$5.00', '+7'],
    ['Calc', '=SUM(B2:B3)', '\'1']
  ], 'signed currency and formula-looking text stay exactly as typed; trailing blank lines are ignored')
  assert.ok(parsed.rows.flat().every((cell) => typeof cell === 'string'), 'nothing is turned into a number')
  assert.deepEqual(parseTablePaste('A\tB\n x \t 1 ').rows, [[' x ', ' 1 ']], 'spaces inside cells are kept')
  assert.deepEqual(parseTablePaste('A\tB\n"1,000"\t2').rows, [['"1,000"', '2']], 'quotes are not interpreted')
  assert.deepEqual(parseTablePaste('A\n1\n2').headers, ['A'], 'one column is a rectangle')
  assert.equal(parseTablePaste('A\tB\r1\t2').ok, true, 'a bare carriage return ends a line')
}
const refused = (paste, pattern, label) => {
  const parsed = parseTablePaste(paste)
  assert.equal(parsed.ok, false, label)
  assert.ok(parsed.errors.some((error) => pattern.test(error)), `${label}: ${JSON.stringify(parsed.errors)}`)
  return parsed
}
refused('', /Paste the table/, 'nothing pasted')
refused(' \n\t\n', /Paste the table/, 'only blanks')
refused('A\tB', /at least one data line/, 'header only')
refused('A\tB\n1', /Line 2 has 1 column, but there are 2 column labels/, 'short row is refused, not padded')
refused('A\tB\n1\t2\t3', /Line 2 has 3 columns, but there are 2 column labels/, 'long row is refused, not trimmed')
refused('A\tB\n1\t2\n\n3\t4', /Line 3 is blank/, 'a blank line inside the table')
refused('A\t\n1\t2', /Column label 2 on line 1 is empty/, 'every column needs a label')
refused('\tB\n1\t2', /Column label 1 on line 1 is empty/, 'a leading blank label')
refused('A\tB\n1\u0000\t2', /Line 2 has a control character/, 'control characters')
refused(`${Array.from({ length: STRUCTURE_LIMITS.columns + 1 }, (_, i) => `c${i}`).join('\t')}\n1`,
  /limited to 20 columns/, 'too many columns')
refused(`A\n${'1\n'.repeat(STRUCTURE_LIMITS.rows + 1)}`, /limited to 500 data lines/, 'too many rows')
{
  const many = refused(`A\tB\n${'1\n'.repeat(12)}`, /Line 2 has 1 column/, 'many ragged rows')
  assert.ok(many.errors.length <= 6 && /More problems follow/.test(many.errors.at(-1)), 'the list is bounded')
}

// ------------------------------------------------------------ valid structure

{
  const result = build(drafts(
    [heading({ text: '  Lead Sheet A-1  ' }), heading({ id: 'h2', page: '2', level: '2', text: 'Cash' })],
    [table({ caption: ' Trial Balance ', paste: 'Account\tCurrent Year\tPrior Year\nCash\t$12,345.00\t($10,000.00)' }),
      table({ id: 't2', page: '2', paste: 'Item\tAmount\nA\t-1\nB\t2' })]
  ))
  assert.equal(result.status, 'ready')
  assert.equal(result.contextKey, 'K1')
  assert.deepEqual(result.meta, {
    headings: [
      { pageIndex: 0, level: 1, text: 'Lead Sheet A-1' },
      { pageIndex: 1, level: 2, text: 'Cash' }
    ],
    tables: [
      { pageIndex: 0, caption: 'Trial Balance', headers: ['Account', 'Current Year', 'Prior Year'],
        rows: [['Cash', '$12,345.00', '($10,000.00)']] },
      { pageIndex: 1, headers: ['Item', 'Amount'], rows: [['A', '-1'], ['B', '2']] }
    ]
  }, 'engine contract: zero-based pageIndex, numeric level, headers/rows/optional caption')
  assert.ok(!('caption' in result.meta.tables[1]), 'a blank caption is omitted')
  assert.deepEqual(JSON.parse(JSON.stringify(result.meta)), result.meta, 'plain data only')
  assert.deepEqual(structureReport(result), { ok: true, meta: result.meta, contextKey: 'K1' })
}
{
  const only = build(drafts([], [table({ page: '5' })]))
  assert.equal(only.status, 'ready')
  assert.deepEqual(Object.keys(only.meta), ['tables'], 'no empty headings key')
  assert.equal(only.meta.tables[0].pageIndex, 4, 'the last binder page is allowed')
  const onlyHeading = build(drafts([heading()]))
  assert.deepEqual(Object.keys(onlyHeading.meta), ['headings'])
}
{
  const input = drafts([heading()], [table()])
  const snapshot = JSON.stringify(input)
  build(input)
  assert.equal(JSON.stringify(input), snapshot, 'building never changes the drafts')
}

// --------------------------------------------- default and blank are omitted

assert.deepEqual(build(drafts()), { status: 'none' })
assert.deepEqual(build(drafts([heading({ page: '', text: '', level: '4' })], [table({ page: '', caption: '', paste: '' })])),
  { status: 'none' }, 'blank entries (even with a chosen level) send nothing')
assert.deepEqual(build(drafts([heading({ page: ' ', text: '  ' })], [table({ page: '', caption: ' ', paste: '\n\t\n' })])),
  { status: 'none' }, 'whitespace-only entries send nothing')
assert.equal(structureReport({ status: 'none' }), null)
assert.equal(build(drafts([], [], 'STALE-BUT-EMPTY')).status, 'none', 'stale stamp with nothing described is not an error')

// ------------------------------------------------- invalid entries are refused

invalid(drafts([heading({ page: '' })]), /Enter the page number/, CTX, 'missing page')
invalid(drafts([heading({ page: '0' })]), /whole number starting at 1/, CTX, 'zero page')
invalid(drafts([heading({ page: '1.5' })]), /whole number starting at 1/, CTX, 'decimal page')
invalid(drafts([heading({ page: 'two' })]), /whole number starting at 1/, CTX, 'text page')
invalid(drafts([heading({ page: '6' })]), /past the end of the binder \(5 pages\)/, CTX, 'page past the binder')
invalid(drafts([], [table({ page: '6' })]), /past the end of the binder \(5 pages\)/, CTX, 'table past the binder')
invalid(drafts([heading({ level: '' })]), /level from 1 to 6/, CTX, 'no level')
invalid(drafts([heading({ level: '7' })]), /level from 1 to 6/, CTX, 'level 7')
invalid(drafts([heading({ level: '0' })]), /level from 1 to 6/, CTX, 'level 0')
invalid(drafts([heading({ level: '1.5' })]), /level from 1 to 6/, CTX, 'fractional level')
invalid(drafts([heading({ text: '' })]), /Enter the heading text/, CTX, 'page without text')
invalid(drafts([heading({ page: '', text: 'Lead' })]), /Enter the page number/, CTX, 'text without page')
invalid(drafts([heading({ text: 'A\nB' })]), /single line/, CTX, 'multi-line heading')
invalid(drafts([heading({ text: 'A\tB' })]), /control or tab/, CTX, 'tab in heading')
invalid(drafts([heading({ text: 'x'.repeat(STRUCTURE_LIMITS.textLength + 1) })]), /longer than 500/, CTX, 'long heading')
invalid(drafts([], [table({ page: '' })]), /Enter the page number/, CTX, 'table without page')
invalid(drafts([], [table({ paste: '' , caption: 'Only a caption' })]), /Paste the table/, CTX, 'caption only')
invalid(drafts([], [table({ paste: 'A\tB\n1' })]), /Line 2 has 1 column/, CTX, 'ragged table')
invalid(drafts([], [table({ caption: 'One\nTwo' })]), /single line/, CTX, 'multi-line caption')
{
  const result = invalid(drafts([heading({ id: 'a', page: '', text: '' }), heading({ id: 'b', page: '9' })],
    [table({ id: 'c' })]), /past the end/, CTX, 'one bad entry')
  assert.equal(result.issues.find((issue) => /past the end/.test(issue.message)).label, 'Heading 2')
  assert.equal(result.issues.find((issue) => /past the end/.test(issue.message)).id, 'b')
  assert.equal(structureReport(result).ok, false, 'a good table does not rescue a bad heading: nothing is partly sent')
}
invalid(drafts(Array.from({ length: STRUCTURE_LIMITS.headings + 1 }, (_, i) =>
  heading({ id: `h${i}` }))), /at most 100 headings/, CTX, 'too many headings')

// unsupported index combination: pages the printable index appends cannot be described
{
  const withIndex = { ...CTX, indexPageCount: 2 }
  invalid(drafts([heading({ page: '6' })]), /printable index page. Only binder pages 1 to 5/, withIndex, 'index page 6')
  invalid(drafts([], [table({ page: '7' })]), /printable index page/, withIndex, 'index page 7')
  invalid(drafts([heading({ page: '8' })]), /past the end of the binder/, withIndex, 'beyond the index')
  assert.equal(build(drafts([heading({ page: '5' })]), withIndex).status, 'ready', 'binder pages still work with an index')
}

// heading hierarchy: only what no ordering can satisfy is refused here
invalid(drafts([heading({ level: '2' })]), /first heading in the binder \(page 1\) must be level 1/, CTX, 'starts at H2')
invalid(drafts([heading({ page: '3', level: '1' }), heading({ id: 'h2', page: '1', level: '2' })]),
  /first heading in the binder \(page 1\) must be level 1/, CTX, 'first page in order, not entry order')
invalid(drafts([heading(), heading({ id: 'h2', page: '2', level: '3' })]), /level 3 is used but level 2 is not/, CTX, 'H1 then H3')
assert.equal(build(drafts([heading({ level: '2' }), heading({ id: 'h2', level: '1' })])).status, 'ready',
  'same page: the order on the page is the engine\'s to decide')
assert.equal(build(drafts([heading(), heading({ id: 'h2', page: '2', level: '2' }),
  heading({ id: 'h3', page: '3', level: '3' }), heading({ id: 'h4', page: '4', level: '2' })])).status, 'ready')

// stale: written against another page order, source or document
{
  const stale = invalid(drafts([heading()], [], 'OLD'), /page order or sources changed/, CTX, 'stale drafts')
  assert.equal(stale.issues.find((issue) => /changed/.test(issue.message)).id, null)
  assert.equal(build(confirmStructureDrafts(drafts([heading()], [], 'OLD'), 'K1')).status, 'ready',
    'confirming the page numbers against the current order clears it')
  invalid(drafts([], [table()], 'OLD'), /page order or sources changed/, CTX, 'stale table')
}

// ------------------------------------------------------------ draft helpers

{
  let state = emptyStructureDrafts('K1')
  assert.deepEqual(state, { stamp: 'K1', seq: 1, headings: [], tables: [] })
  const h = addHeadingDraft(state); state = h.drafts
  const t = addTableDraft(state); state = t.drafts
  const h2 = addHeadingDraft(state); state = h2.drafts
  assert.equal(new Set([h.id, t.id, h2.id]).size, 3, 'ids are unique')
  assert.deepEqual(state.headings[0], { id: h.id, page: '', level: '1', text: '' })
  assert.deepEqual(state.tables[0], { id: t.id, page: '', caption: '', paste: '' })
  state = updateHeadingDraft(state, h.id, { page: '2', text: 'Lead' })
  state = updateTableDraft(state, t.id, { caption: 'TB' })
  assert.equal(state.headings[0].page, '2')
  assert.equal(state.headings[1].page, '', 'only the edited entry changes')
  assert.equal(state.tables[0].caption, 'TB')
  state = removeStructureDraft(state, h.id)
  assert.deepEqual(state.headings.map((entry) => entry.id), [h2.id], 'removal is by id')
  const again = addHeadingDraft(state)
  assert.ok(![h.id, t.id, h2.id].includes(again.id), 'an id is never reused after removal')
  state = removeStructureDraft(state, t.id)
  assert.equal(state.tables.length, 0)
  const fresh = emptyStructureDrafts('K2')
  assert.deepEqual(fresh.headings, [], 'a new preflight starts empty: nothing carries over')
  assert.notEqual(fresh.headings, emptyStructureDrafts('K2').headings)
}

// ---------------------------------------------------------- context identity

{
  const source = (over = {}) => ({ id: 's1', path: '/a.pdf', fingerprint: { sha256: 'aa' }, ...over })
  const pages = [
    { id: 'p1', source: 's1', index: 0, rotate: 0 },
    { id: 'p2', source: 's1', index: 1, rotate: 0 }
  ]
  const session = { pages, sources: [source(), { id: 'unused', path: '/z.pdf' }] }
  const base = structureContextFor(session, 'doc-1')
  assert.equal(base.pageCount, 2)
  assert.ok(!('pageLabels' in base))
  assert.equal(structureContextFor(session, 'doc-1').key, base.key, 'stable for the same binder')
  const differs = (other, label) => assert.notEqual(structureContextFor(other, 'doc-1').key, base.key, label)
  differs({ ...session, pages: [pages[1], pages[0]] }, 'page order')
  differs({ ...session, pages: [pages[0]] }, 'page removed')
  differs({ ...session, pages: [pages[0], { ...pages[1], index: 5 }] }, 'different source page')
  differs({ ...session, pages: [pages[0], { ...pages[1], rotate: 90 }] }, 'rotation')
  differs({ ...session, pages: [pages[0], { ...pages[1], id: 'p9' }] }, 'page identity')
  differs({ ...session, sources: [source({ fingerprint: { sha256: 'bb' } }), session.sources[1]] }, 'source bytes')
  differs({ ...session, sources: [source({ path: '/moved.pdf' }), session.sources[1]] }, 'source path')
  assert.equal(structureContextFor({ ...session, sources: [source(), { id: 'unused', path: '/other.pdf' }] }, 'doc-1').key,
    base.key, 'a source no page uses does not matter')
  assert.notEqual(structureContextFor(session, 'doc-2').key, base.key, 'another opened binder never matches')
  const labelled = structureContextFor(session, 'doc-1', (index) => ['i', 'ii'][index])
  assert.deepEqual(labelled.pageLabels, ['i', 'ii'])
  assert.equal(labelled.key, base.key, 'labels are display only')
  // a draft written against one order is stale under the other
  const written = drafts([heading()], [], base.key)
  assert.equal(build(written, base).status, 'ready')
  const reordered = structureContextFor({ ...session, pages: [pages[1], pages[0]] }, 'doc-1')
  invalid(written, /page order or sources changed/, reordered, 'reorder after writing')
}

// ------------------------------------------------ the choice handed to export

{
  assert.deepEqual(accessibleChoiceWithStructure({}, null, 'K1'), { ok: true, choice: {} }, 'default flow is untouched')
  assert.deepEqual(accessibleChoiceWithStructure({ title: 'T', lang: 'fr-CA' }, null, 'K1'),
    { ok: true, choice: { title: 'T', lang: 'fr-CA' } })
  assert.deepEqual(accessibleChoiceWithStructure(accessibleExportMeta(' Title ', ''), null, 'K1'),
    { ok: true, choice: { title: 'Title' } }, 'a blank language stays omitted')
  const ready = structureReport(build(drafts([heading()], [table()])))
  const merged = accessibleChoiceWithStructure({ title: 'T', lang: 'fr-CA' }, ready, 'K1')
  assert.equal(merged.ok, true)
  assert.deepEqual(merged.choice, { title: 'T', lang: 'fr-CA', ...ready.meta })
  assert.deepEqual(accessibleChoiceWithStructure({}, ready, 'K1').choice, ready.meta, 'no title or language keys appear from nowhere')
  const staleNow = accessibleChoiceWithStructure({}, ready, 'K2')
  assert.equal(staleNow.ok, false)
  assert.match(staleNow.message, /binder changed/)
  const bad = accessibleChoiceWithStructure({}, structureReport(build(drafts([heading({ page: '9' })]))), 'K1')
  assert.equal(bad.ok, false)
  assert.match(bad.message, /need attention/)
  assert.ok(!('choice' in bad), 'a refusal carries no partial choice')
  assert.deepEqual(accessibleExportMeta('', ''), {})
  assert.deepEqual(accessibleExportMeta(' T ', ' fr-CA '), { title: 'T', lang: 'fr-CA' })
}

// ----------------------------------------- export spec: only when asked for

{
  const base = {
    ...newSession(),
    sources: [{ id: 'src_1', path: '/granted/a.pdf', name: 'a.pdf', nPages: 2, kind: 'pdf', outline: [] }],
    pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0 }, { id: 'pg_2', source: 'src_1', index: 1, rotate: 0 }]
  }
  const ready = build(drafts([heading()], [table({ page: '2' })]))
  const spec = toExportSpec(base, '/x.pdf', { flatten: true, embedSession: false, accessible: true,
    accessibleMeta: { title: 'T', ...ready.meta } })
  assert.equal(spec.accessible, true)
  assert.deepEqual(spec.accessible_meta, { title: 'T', ...ready.meta })
  assert.deepEqual(spec.accessible_meta.headings[0], { pageIndex: 0, level: 1, text: 'Lead Sheet A-1' })
  const unchecked = toExportSpec(base, '/x.pdf', { flatten: true, embedSession: false, accessibleMeta: { title: 'T', ...ready.meta } })
  assert.ok(!('accessible' in unchecked) && !('accessible_meta' in unchecked), 'unchecked means nothing is sent')
  const plain = toExportSpec(base, '/x.pdf', { flatten: true, embedSession: false, accessible: true, accessibleMeta: {} })
  assert.deepEqual(plain.accessible_meta, {}, 'ticked with nothing described is the existing default')
}

// -------------------------------------------------------- the engine contract

{
  const engine = read('../../engine/workpaper_engine/accessible_export.py')
  const binder = read('../../engine/workpaper_engine/binder.py')
  const engineTests = read('../../engine/tests/test_accessible_export.py')
  const captionTests = read('../../engine/tests/test_accessible_table_caption.py')
  for (const needle of [
    'h.get("pageIndex", 0)', 'h.get("level", 1)', 'h.get("text", "")', '1 <= raw_lvl <= 6',
    'tbl.get("pageIndex", 0)', 'tbl.get("headers")', 'tbl.get("rows")',
    'HEADING_CONTENT_MISMATCH', 'TABLE_CONTENT_MISMATCH', 'IRREGULAR_TABLE', 'INVALID_HEADING_HIERARCHY',
    'First document heading must be level 1', 'Validation complete'
  ]) assert.ok(engine.includes(needle), `engine contract changed: ${needle}`)
  // Caption rule, independent of how the engine spells the lookup: a missing, null or blank
  // caption means "no caption"; a non-blank one must match adjacent unclaimed printed text
  // or the export is refused with TABLE_CAPTION_MISMATCH and no output.
  const captionRule = engine.slice(engine.indexOf('raw_caption = tbl.get("caption")'))
  assert.ok(engine.includes('raw_caption = tbl.get("caption")'), 'engine reads the optional caption key')
  assert.match(captionRule, /caption_str = "" if raw_caption is None else str\(raw_caption\)\.strip\(\)\s+[\s\S]*?if caption_str:/,
    'missing, null and blank captions are treated as no caption')
  assert.match(captionRule, /if caption_str:[\s\S]*?else:[\s\S]*?raise AccessibleExportRefusal\(\s*"TABLE_CAPTION_MISMATCH"/,
    'a non-blank caption with no adjacent unclaimed match is refused')
  assert.ok(/not in claimed_lines\[raw_pidx\]/.test(captionRule) && captionRule.includes('"before"') && captionRule.includes('"after"'),
    'only unclaimed lines directly before or after the table can be the caption')
  for (const needle of ['"Incorrect caption"', 'PDFUA_TABLE_CAPTION_MISMATCH', '["", "   ", None, ...]']) {
    assert.ok(captionTests.includes(needle), `engine caption test covers: ${needle}`)
  }
  assert.ok(binder.includes('UNSUPPORTED_SOURCE_STRUCTURE') && binder.includes('("headings", "tables", "reading_order")'),
    'already tagged pages refuse new headings and tables')
  assert.ok(binder.includes('index_plan is not None') && binder.includes('out.add_pages_from(src, [entry["index"]])'),
    'binder pages come first, in order; index pages are appended after them')
  assert.ok(engineTests.includes('assert not out_tbl.exists()') && engineTests.includes('assert not out_head.exists()'),
    'engine mismatches leave no output file')
}

// ------------------------------------------------------------ markup: editor

const ref = createRef()
const editor = (over = {}) => renderToStaticMarkup(createElement(AccessibleStructureEditor, {
  drafts: drafts(), issues: [], context: { key: 'K1', pageCount: 5, pageLabels: ['1', 'A-1', '3', '4', '5'] },
  stale: false, onChange() {}, onConfirm() {}, summaryVisible: false, summaryRef: ref, ...over
}))
{
  const empty = editor()
  assert.ok(empty.includes('Headings and tables (optional)') && empty.includes('Add heading') && empty.includes('Add table'))
  assert.ok(empty.includes('This binder has 5 pages'))
  assert.ok(empty.includes('tab-separated') && empty.includes('first line is the column labels'), 'help covers the paste format')
  assert.ok(empty.includes('formulas are never calculated') && empty.includes('(1,234.00)'), 'help covers signed values')
  assert.ok(empty.includes('already have tags'), 'help warns about tagged pages')
  assert.ok(!/<fieldset|<textarea/.test(empty), 'no entry until one is added')
  assert.ok(!/JSON|\{"/.test(empty), 'no raw JSON')

  const filled = editor({
    drafts: drafts(
      [heading({ page: '2', level: '2', text: 'Cash <b>&</b>' })],
      [table({ page: '2', caption: 'Trial Balance', paste: 'Account\tCurrent Year\nCash\t($1,234.00)\nLoan\t-5.00' })]
    )
  })
  for (const label of ['Page number', 'Heading level', 'Exact heading text', 'Table caption (optional, as printed)',
    'Table data, tab-separated (first line is the column labels)']) {
    assert.ok(filled.includes(label), `labelled field: ${label}`)
  }
  assert.ok(filled.includes('<legend>Heading 1</legend>') && filled.includes('<legend>Table 1</legend>'))
  assert.ok(filled.includes('aria-label="Remove heading 1"') && filled.includes('aria-label="Remove table 1"'), 'entries can be removed')
  assert.equal((filled.match(/<option /g) ?? []).length, 6, 'levels 1 to 6')
  assert.ok(filled.includes('<textarea'), 'paste area')
  assert.ok(filled.includes('Cash &lt;b&gt;&amp;&lt;/b&gt;') && !filled.includes('<b>&</b>'), 'typed text is escaped')
  assert.ok(/level 2 heading <bdi>Cash &lt;b&gt;&amp;&lt;\/b&gt;<\/bdi> on Binder page 2, labelled A-1/.test(filled), 'heading preview')
  assert.ok(/2 columns,\s*2 data rows, on Binder page 2, labelled A-1/.test(filled), 'table preview summary')
  assert.ok(filled.includes('<th scope="col"><bdi>Account</bdi></th>'), 'column labels are column headers')
  assert.ok(filled.includes('<td><bdi>($1,234.00)</bdi></td>') && filled.includes('<td><bdi>-5.00</bdi></td>'),
    'signed currency strings are shown exactly')
  assert.ok(filled.includes('<caption><bdi>Trial Balance</bdi></caption>'))
  assert.ok(filled.includes('aria-label="Table 1 parsed preview"'))
  assert.ok(!filled.includes('role="alert"'), 'no alert until a send was stopped')

  const two = editor({ drafts: drafts([heading(), heading({ id: 'h2', page: '2', level: '2', text: 'Cash' })]) })
  assert.ok(two.includes('Heading 1') && two.includes('Heading 2'), 'multiple entries')

  const failing = editor({
    drafts: drafts([heading({ page: '9' })]),
    issues: [{ id: 'h1', label: 'Heading 1', message: 'Page 9 is past the end of the binder (5 pages).' }],
    summaryVisible: true
  })
  assert.ok(failing.includes('id="preflight-structure-h1-issues"'))
  assert.ok(/aria-describedby="preflight-structure-page-help preflight-structure-h1-issues"/.test(failing),
    'the page field points at its own problem')
  assert.ok(failing.includes('aria-invalid="true"'))
  assert.ok(failing.includes('role="alert"') && failing.includes('The copy was not created'))
  assert.ok(failing.includes('Heading 1: Page 9 is past the end'))

  const stale = editor({
    drafts: drafts([heading()], [], 'OLD'),
    issues: [{ id: null, label: 'Headings and tables', message: 'The page order or sources changed after these entries were written.' }],
    stale: true
  })
  assert.ok(stale.includes('Confirm page numbers for the current order') && stale.includes('page order or sources changed'))
  assert.ok(!editor().includes('Confirm page numbers for the current order'))
}

// ----------------------------------------------------------- markup: dialog

const fixture = {
  ...newSession(),
  sources: [{ id: 'src_1', path: '/granted/a.pdf', name: 'a.pdf', nPages: 2, kind: 'pdf', outline: [] }],
  pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0 }, { id: 'pg_2', source: 'src_1', index: 1, rotate: 0 }]
}
const dialog = (extra = {}) => renderToStaticMarkup(createElement(SendOutPreflight, {
  snapshot: reviewSnapshot(fixture), confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {},
  indexPreview: null, indexBusy: false, indexError: null, includeIndex: false, onPreviewIndex() {}, onIncludeIndex() {},
  ...extra
}))
{
  const context = { key: 'K1', pageCount: 2 }
  const none = dialog()
  assert.ok(!none.includes('Accessible tagged export') && !none.includes('Headings and tables'), 'no section without the opt-in handler')
  const unchecked = dialog({ onIncludeAccessible() {}, structureContext: context })
  assert.ok(unchecked.includes('Accessible tagged export (optional)'))
  assert.ok(!unchecked.includes('Headings and tables') && !unchecked.includes('Document title'), 'unchecked shows nothing extra')
  const legacy = dialog({ onIncludeAccessible() {}, includeAccessible: true })
  assert.ok(legacy.includes('Document title') && legacy.includes('Language override'))
  assert.ok(!legacy.includes('Headings and tables'), 'without a context the section is exactly as before')
  const checked = dialog({ onIncludeAccessible() {}, includeAccessible: true, structureContext: context })
  assert.ok(checked.includes('Headings and tables (optional)') && checked.includes('This binder has 2 pages'))
  assert.ok(checked.indexOf('Language override') < checked.indexOf('Headings and tables'), 'title and language stay first')
  assert.match(checked.match(/<input[^>]*type="text"[^>]*>/)[0], /placeholder="LedgerPDF Accessible Workpaper"/,
    'the first text field is still the document title')
  assert.ok((checked.includes('Continue to save') || checked.includes('Send anyway')) && checked.includes('role="dialog"') && checked.includes('aria-modal="true"'))
  assert.ok(/<section[^>]*class="preflight"[^>]*tabindex="-1"/.test(checked) && /<h2 tabindex="-1">/.test(checked),
    'focus handling markup is unchanged')
}

// ------------------------------------------------------------ source wiring

{
  const pre = read('../src/renderer/src/components/SendOutPreflight.tsx')
  const app = read('../src/renderer/src/App.tsx')
  const model = read('../src/renderer/src/accessible-structure.ts')
  const view = read('../src/renderer/src/components/AccessibleStructureEditor.tsx')
  const css = read('../src/renderer/src/accessible-structure.css')

  assert.ok(pre.includes('unlessStructureBlocked(onContinue)') && pre.includes('unlessStructureBlocked(onArmAnyway)'),
    'both send paths stop on an invalid description')
  assert.match(pre, /useState<StructureDrafts>\(\(\) => emptyStructureDrafts\(/, 'drafts live in the preflight and start empty')
  assert.match(pre, /useEffect\(\(\) => \(\) => \{ reportTo\.current\?\.\(null\) \}, \[\]\)/, 'unmounting reports nothing')
  assert.match(pre, /includeAccessible && structureCheckContext/, 'only described when the box is checked')
  assert.match(pre, /includeIndex && indexPreview \? indexPreview\.index_page_count : 0/, 'the reviewed index is known to the check')
  assert.match(pre, /includeAccessible && structureCheckContext && \(\s*<AccessibleStructureEditor/)
  assert.ok(pre.includes('dialogKeyHandler') && pre.includes("document.addEventListener('keydown', onKey, true)"),
    'the dialog keyboard handler is kept')

  assert.equal((app.match(/accessibleExportMeta\(accessibleTitle, accessibleLang\)/g) ?? []).length, 2,
    'the title and language helper is still used on both paths')
  assert.equal((app.match(/accessibleChoiceWithStructure\(/g) ?? []).length, 2, 'both export paths merge through the checked helper')
  assert.ok((app.match(/setAccessibleStructure\(null\)/g) ?? []).length >= 5, 'cleared on open, close, review, continue and send anyway')
  assert.ok(app.includes('accessibleLang, accessibleStructure'), 'changing the description invalidates a "send anyway" confirmation')
  assert.ok(app.includes('structureContext={structureContext}') && app.includes('onAccessibleStructureChange={setAccessibleStructure}'))
  assert.match(app, /structureContextFor\(session, sendDocument,/, 'the key follows the open document and page order')
  assert.match(app, /described && !described\.ok/, 'a refused description stops the export with a message')
  assert.doesNotMatch(app, /accessibleStructure[^\n]*(localStorage|sessionStorage|JSON\.stringify)/, 'drafts are not persisted')
  assert.doesNotMatch(app, /accessibleLang\.trim\(\) \|\|/, 'no inline language fallback')
  assert.doesNotMatch(app, /en-US/)

  for (const [name, text] of [['model', model], ['editor', view], ['style', css], ['test', read('../scripts/verify-accessible-structure.mjs')]]) {
    assert.ok(!text.includes(EM_DASH), `${name} has no em dash`)
  }
  assert.doesNotMatch(model + view, /localStorage|sessionStorage|indexedDB|fetch\(|XMLHttpRequest|window\.wpt|JSON\.parse|\beval\(|new Function|readFile|pdf\.?js|pdfjs/i,
    'no storage, network, PDF reading or formula evaluation')
}

console.log('accessible-structure: ok')
