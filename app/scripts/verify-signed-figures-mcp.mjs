/**
 * Accounting-style signs end to end: real PDF extraction, the desktop picker and
 * Find-hit selection, the public agent tools, and save/reopen of the exact source.
 * Needs `npm run build:mcp` first, like the other MCP checks.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const root = mkdtempSync(path.join(tmpdir(), 'wpt-signed-figures-'))
const require = createRequire(import.meta.url)
const source = path.join(root, 'signed-figures.pdf')
const profile = isolatedAgentAccess(root, [root])
const engineDir = path.resolve(APP, '..', 'engine')

const generated = spawnSync(buildPython(), ['-c', `
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
import pikepdf, os, sys
w = lambda text: stringWidth(text, 'Helvetica', 14)
c = canvas.Canvas(sys.argv[1], pagesize=(612, 792), pageCompression=0)
c.setFont('Helvetica', 14)
def row(y, label, *cells):
    c.drawString(40, y, label)
    for x, text in cells:
        c.drawString(x, y, text)
row(720, 'Utilities refund', (300, '( 125.00 )'))
row(680, 'Bank fee', (300, '45.50'), (300 + w('45.50') + 6, '-'))
row(640, 'Vendor A', (300, '( 60.00 )'))
# Invisible text on Vendor A's row: raw page text only, never painted ink.
c._code.append('q BT /F1 14 Tf 3 Tr 450 640 Td (Ghost) Tj ET Q')
row(600, 'Vendor B', (300, '( 60.00 )'))
row(560, 'Plain deposit', (300, '300.00'))
row(520, 'Zero adjustment', (300, '( 0.00 )'))
row(480, 'Leading minus', (300, '- 80.00'))
row(440, 'Debit memo', (300, '90.00'), (300 + w('90.00') + 6, 'DR'))
row(400, 'Credit memo', (300, '95.00'), (300 + w('95.00') + 6, 'CR'))
row(360, 'Tight columns', (300, '10.00'), (300 + w('10.00') + 4, '-'), (300 + w('10.00') + 4 + w('-') + 6, '20.00'))
row(320, 'Compact', (300, '(15.00)'))
c.showPage()
c.setFont('Helvetica', 14)
row(700, 'Rotated rebate', (300, '( 33.00 )'))
c.showPage()
c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.pages[1].Rotate = 90
    pdf.save(sys.argv[1] + '.rotated')
os.replace(sys.argv[1] + '.rotated', sys.argv[1])
`, source], { encoding: 'utf8' })
assert.equal(generated.status, 0, generated.stderr)

function engine(command) {
  const run = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: engineDir, input: JSON.stringify(command), encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: engineDir }
  })
  assert.equal(run.status, 0, run.stderr)
  return JSON.parse(run.stdout)
}

const probe = engine({ cmd: 'probe', path: source }).probe
const sha = probe.fingerprint.sha256
const rawPage = (index) => engine({ cmd: 'text', path: source, pages: [index], words: true }).text.pages[0].words
const checkedPage = (index) => engine({ cmd: 'text', path: source, pages: [index], words: true,
  validated_pdf_words: true, expected_sha256: sha })
const union = (boxes) => [Math.min(...boxes.map((b) => b[0])), Math.min(...boxes.map((b) => b[1])),
  Math.max(...boxes.map((b) => b[2])), Math.max(...boxes.map((b) => b[3]))]

// ---- raw extraction: the signed figure spans exactly its sign tokens and amount.
const raw = rawPage(0)
const checked = checkedPage(0)
const words = checked.text.pages[0].words
const rawWord = (text, label) => {
  const found = raw.filter((w) => w.t === text && (!label || w.row?.includes(label)))
  assert.equal(found.length, 1, `${text} ${label ?? ''}`)
  return found[0]
}
const near = (amount, token) => raw.filter((w) => w.t === token && Math.abs(w.ny - amount.ny) < 0.012 &&
  Math.abs(w.nx - amount.nx) < 0.09)
const figureTexts = words.filter((w) => /\d/.test(w.t)).map((w) => w.t)
for (const refused of ['80.00', '90.00', '95.00', '10.00', '20.00']) {
  assert.ok(!figureTexts.some((text) => text.includes(refused)), `${refused} must stay refused: ${figureTexts}`)
}
assert.ok(!figureTexts.includes('125.00') && !figureTexts.includes('45.50') && !figureTexts.includes('0.00'),
  'a bare amount never stands in for its signed figure')
const expectedUnion = {
  '(125.00)': union([rawWord('125.00').box, ...near(rawWord('125.00'), '(').map((w) => w.box),
    ...near(rawWord('125.00'), ')').map((w) => w.box)]),
  '45.50-': union([rawWord('45.50').box, ...near(rawWord('45.50'), '-').map((w) => w.box)])
}
for (const [text, expected] of Object.entries(expectedUnion)) {
  const figure = words.find((w) => w.t === text)
  assert.ok(figure, `${text} missing from validated words: ${figureTexts}`)
  assert.deepEqual(figure.box, expected, `${text} rectangle spans only sign and amount`)
  assert.equal(figure.rawOccurrenceCount, 1)
}

// ---- desktop: picker candidates, Find-hit selection, save/reopen, rotation.
const modelPath = path.join(root, 'session-model.cjs')
const figuresPath = path.join(root, 'printed-figures.cjs')
await Promise.all([
  build({ entryPoints: [path.join(APP, 'src/renderer/src/session.ts')], bundle: true,
    platform: 'node', format: 'cjs', outfile: modelPath, logLevel: 'silent' }),
  build({ entryPoints: [path.join(APP, 'src/renderer/src/printed-figures.ts')], bundle: true,
    platform: 'node', format: 'cjs', outfile: figuresPath, logLevel: 'silent' })
])
const model = require(modelPath)
const figures = require(figuresPath)
let desktop = model.addSource(model.newSession(), probe)
const page = desktop.pages[0]
const identity = model.tapeSourceIdentity(desktop, page)
const candidates = figures.printedFigures(words, page, identity.fingerprint, identity.sourceIndex)
const picked = (text) => candidates.filter((candidate) => candidate.source.text === text)
assert.equal(picked('(125.00)').length, 1)
assert.equal(picked('(125.00)')[0].negative, true)
assert.equal(picked('(125.00)')[0].value, 125)
assert.equal(picked('45.50-')[0].negative, true)
assert.equal(picked('(60.00)').length, 2, 'duplicate figures stay distinct occurrences')
assert.equal(picked('300.00')[0].negative, false)
assert.equal(Object.is(model.printedFigureCents('(0.00)'), -0), true)
assert.equal(picked('(0.00)')[0].negative, true)
assert.equal(model.statedPrintedFigureCents('( 125.00 )'), -12500)
assert.equal(model.statedPrintedFigureCents('45.50 -'), -4550)
assert.equal(model.statedPrintedFigureCents('1 234'), null)
assert.equal(model.statedPrintedFigureCents(' 12'), null)
assert.equal(candidates.filter((candidate) => /\b(80|90|95|10|20)\.00/.test(candidate.source.text)).length, 0)
const hit = (text, label) => ({ text, rect: rawWord(text, label).box, source: 'native' })
const viaFind = figures.verifiedFindFigure(words, page, identity.fingerprint, identity.sourceIndex, hit('125.00'))
assert.equal(viaFind?.source.text, '(125.00)')
assert.equal(viaFind?.negative, true)
assert.deepEqual(viaFind?.source.rect, expectedUnion['(125.00)'])
assert.equal(figures.verifiedFindFigure(words, page, identity.fingerprint, identity.sourceIndex, hit('80.00')), null)
assert.equal(figures.verifiedFindFigure(words, page, identity.fingerprint, identity.sourceIndex, hit('90.00')), null)
assert.equal(figures.verifiedFindFigure(words, page, identity.fingerprint, identity.sourceIndex,
  { ...hit('125.00'), source: 'ocr' }), null)

const tape = model.addTape(desktop, { page: page.id, nx: 0.8, ny: 0.4, entries: [] })
desktop = model.pushTapeEntry(tape.session, tape.id, { value: viaFind.value, op: viaFind.negative ? '-' : '+',
  source: { ...viaFind.source, context: viaFind.context } })
const saved = JSON.parse(JSON.stringify(model.toSaved(desktop)))
const reopened = model.parseSession(saved)
assert.ok('session' in reopened, JSON.stringify(reopened))
const line = reopened.session.tapes[0].entries[0]
assert.equal(line.op, '-')
assert.equal(line.value, 125)
assert.equal(line.source.text, '(125.00)')
assert.deepEqual(line.source.rect, expectedUnion['(125.00)'])
assert.equal(model.printedFigureCents(line.source.text), -12500)
assert.ok(model.tapeSourceAvailable(reopened.session, line.source))
assert.ok(figures.sourceWordPresent(words, page, line.source), 'exact source present on reopen')
const turned = { ...page, rotate: 90 }
const [x0, y0, x1, y1] = expectedUnion['(125.00)']
const turnedFigure = figures.printedFigures(words, turned, identity.fingerprint, identity.sourceIndex)
  .find((candidate) => candidate.source.text === '(125.00)')
assert.ok([1 - y1, x0, 1 - y0, x1].every((edge, i) => Math.abs(edge - turnedFigure.source.rect[i]) < 1e-9))

// ---- agent: public Find and append tools, then save and reopen the binder.
const client = new Client({ name: 'signed-figures-acceptance', version: '1' })
try {
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')],
    env: { ...process.env, ...profile.env, WPT_NO_LIVE: '1' } }))
  async function call(name, args = {}, error = false) {
    const reply = await client.callTool({ name, arguments: args })
    const body = reply.content.map((part) => part.text ?? '').join('\n')
    assert.equal(!!reply.isError, error, `${name}: ${body}`)
    return body
  }
  await call('binder_add_pdfs', { paths: [source] })
  const ids = [...(await call('binder_status')).matchAll(/^\d+\s+(pg_\d+)\b/gm)].map((found) => found[1])
  assert.equal(ids.length, 2)
  const [first, second] = ids
  await call('binder_add_tape', { pageId: first, nx: 0.8, ny: 0.4, entries: [250], title: 'Signed figures' })
  const tapeId = (await call('binder_annotations')).match(/\b(tp_\d+)\b/)?.[1]
  assert.ok(tapeId)
  const hitFor = async (query, label, pageId = first) => {
    const body = await call('binder_find', { query, pageId })
    const found = body.split('\n').find((part) => part.includes(label) && /hitId [a-f0-9]{64}/.test(part))
    assert.ok(found, `missing ${label}: ${body}`)
    return found.match(/hitId ([a-f0-9]{64})/)[1]
  }
  const append = (args, error = false) => call('binder_append_found_figure', { tapeId, pageId: first, ...args }, error)

  const refund = await hitFor('125.00', 'Utilities refund')
  assert.match(await append({ hitId: refund, amount: '125.00' }, true), /disagrees with the tape amount/)
  assert.match(await append({ hitId: refund, amount: '( 125.00 )' }), /\(-125\.00\)/)
  // Equivalent signed spellings of the same whole-cent amount are the same
  // figure: they are recognized as the occurrence already on the tape.
  assert.match(await append({ hitId: refund, amount: '(125.00)' }, true), /already on the selected tape/)
  assert.match(await append({ hitId: refund, amount: '-125.00' }, true), /already on the selected tape/)
  const fee = await hitFor('45.50', 'Bank fee')
  assert.match(await append({ hitId: fee, amount: '45.50' }, true), /disagrees with the tape amount/)
  assert.match(await append({ hitId: fee, amount: '45.50 -' }), /\(-45\.50\)/)
  const duplicates = await call('binder_find', { query: '60.00', pageId: first })
  assert.match(duplicates, /2 hit\(s\)/)
  const vendorB = duplicates.split('\n').find((part) => part.includes('Vendor B')).match(/hitId ([a-f0-9]{64})/)[1]
  assert.match(await append({ hitId: vendorB, amount: '(60.00)' }, true), /repeats|unique row/i)
  // Only ink-validated row text disambiguates. Invisible raw text on the other
  // duplicate's row, or the other row's label, never selects this occurrence.
  assert.match(await append({ hitId: vendorB, amount: '(60.00)', context: 'Ghost' }, true), /repeats|unique row/i)
  assert.match(await append({ hitId: vendorB, amount: '(60.00)', context: 'Vendor A' }, true), /repeats|unique row/i)
  const vendorA = duplicates.split('\n').find((part) => part.includes('Vendor A')).match(/hitId ([a-f0-9]{64})/)[1]
  assert.match(await append({ hitId: vendorA, amount: '(60.00)', context: 'Ghost' }, true), /repeats|unique row/i)
  // The printed row label with its separated signs, as binder_find shows it.
  assert.match(await append({ hitId: vendorB, amount: '(60.00)', context: 'Vendor B ( 60.00 )' }), /\(-60\.00\)/)
  assert.match(await append({ hitId: await hitFor('300.00', 'Plain deposit'), amount: '300.00' }), /\(\+300\.00\)/)
  const zero = await hitFor('0.00', 'Zero adjustment')
  assert.match(await append({ hitId: zero, amount: '0.00' }, true), /disagrees with the tape amount/)
  await append({ hitId: zero, amount: '( 0.00 )' })
  await append({ hitId: await hitFor('15.00', 'Compact'), amount: '-15.00' })

  // Ambiguous, contradictory or unsupported signs and credit/debit markers
  // never yield an amount, whichever polarity a caller supplies.
  for (const [query, label, amounts] of [
    ['80.00', 'Leading minus', ['80.00', '-80.00', '(80.00)', '- 80.00']],
    ['90.00', 'Debit memo', ['90.00', '-90.00', '(90.00)', '90.00-', '90.00 DR']],
    ['95.00', 'Credit memo', ['95.00', '-95.00', '(95.00)', '95.00-', '95.00 CR']],
    ['10.00', 'Tight columns', ['10.00', '10.00-', '(10.00)']],
    ['20.00', 'Tight columns', ['20.00', '-20.00', '(20.00)']]
  ]) {
    const hitId = await hitFor(query, label)
    for (const amount of amounts) {
      assert.match(await append({ hitId, amount }, true),
        /disagrees|invisible|changed|exact printed amount/, `${label} ${amount}`)
    }
  }

  await call('binder_rotate_pages', { pageIds: [second], degrees: 90 })
  const turnedHit = await hitFor('33.00', 'Rotated rebate', second)
  assert.match(await call('binder_append_found_figure', { tapeId, pageId: second, hitId: turnedHit,
    amount: '( 33.00 )' }), /\(-33\.00\)/)

  const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual(rows.rows.map((row) => row.operation), ['+', '-', '-', '-', '+', '-', '-', '-'])
  assert.deepEqual(rows.rows.map((row) => Number(row.amount)), [250, 125, 45.5, 60, 300, 0, 15, 33])
  assert.equal(Number(rows.total), 271.5)
  const history = await call('binder_history')
  const recorded = [...history.matchAll(/printed source (\{[^}]*\})/g)].map((found) => JSON.parse(found[1]))
  const byText = new Map(recorded.map((entry) => [entry.text, entry]))
  assert.deepEqual(byText.get('(125.00)').rect, expectedUnion['(125.00)'], 'agent source spans sign and amount only')
  assert.deepEqual(byText.get('45.50-').rect, expectedUnion['45.50-'])

  // ---- binder_foot with the optional printed column (public nx) on signed figures.
  const foundLine = async (query, label) => {
    const body = await call('binder_find', { query, pageId: first })
    const found = body.split('\n').find((part) => part.includes(label) && /hitId [a-f0-9]{64}/.test(part))
    assert.ok(found, `missing ${label}: ${body}`)
    return { hitId: found.match(/hitId ([a-f0-9]{64})/)[1], nx: Number(found.match(/ nx (\d+(?:\.\d+)?)/)[1]),
      row: found.split('  row ')[1] }
  }
  const sixty = await foundLine('60.00', 'Vendor B')
  const sixtyA = await foundLine('60.00', 'Vendor A')
  const feeHit = await foundLine('45.50', 'Bank fee')
  const refundHit = await foundLine('125.00', 'Utilities refund')
  assert.ok(sixty.row.includes('( 60.00 )'), `public row keeps spaced signs: ${sixty.row}`)
  const src = (hit, context, columnNx) => ({ pageId: first, hitId: hit.hitId,
    ...(context ? { context } : {}), ...(columnNx !== undefined ? { columnNx } : {}) })
  const footArgs = (extra) => ({ pageId: second, label: 'Signed column', amounts: ['(60.00)'],
    expectedTotal: '(60.00)', nx: 0.5, ny: 0.5, ...extra })
  const vendorAStated = src(sixtyA, 'Vendor A ( 60.00 )')
  const beforeFoot = await call('binder_status')

  // Vendor B: the raw public row (spaced parentheses) plus its exact public nx.
  const bColumn = { sources: [src(sixty, sixty.row, sixty.nx)], statedSource: vendorAStated }
  assert.match(await call('binder_foot', footArgs({ ...bColumn, requestId: 'vb-legacy',
    sources: [src(sixty, sixty.row)] })), /^FOOTS/)
  const vendorFoot = await call('binder_foot', footArgs({ ...bColumn, requestId: 'vb-column' }))
  assert.match(vendorFoot, /^FOOTS/)
  const vendorRows = JSON.parse(await call('binder_tape_rows', { tapeId: vendorFoot.match(/Tape (tp_\d+)/)[1] }))
  assert.equal(vendorRows.rows[0].sourceAvailable, true)
  const afterPositive = await call('binder_status')
  const refuse = async (args, pattern) => {
    assert.match(await call('binder_foot', args, true), pattern)
    assert.equal(await call('binder_status'), afterPositive)
  }
  // A column off by a hair, the wrong printed column, or outside the amount.
  for (const wrong of [sixty.nx + 0.00001, sixty.nx - 0.00001, sixty.nx + 0.1, 0.9]) {
    await refuse(footArgs({ ...bColumn, requestId: `vb-wrong-${wrong}`,
      sources: [src(sixty, sixty.row, wrong)] }), /column/i)
  }
  // The other physical row's label, invisible text, a bare sign-less context,
  // and a label shared by both rows never select this occurrence.
  await refuse(footArgs({ ...bColumn, requestId: 'vb-other-row',
    sources: [src(sixty, 'Vendor A ( 60.00 )', sixty.nx)] }), /context|row|repeats/i)
  await refuse(footArgs({ ...bColumn, requestId: 'vb-ghost',
    sources: [src(sixty, 'Ghost', sixty.nx)] }), /context|row|repeats/i)
  await refuse(footArgs({ ...bColumn, requestId: 'vb-shared',
    sources: [src(sixty, '( 60.00 )', sixty.nx)] }), /row|column|unique|repeats/i)
  await refuse(footArgs({ ...bColumn, requestId: 'vb-no-context',
    sources: [src(sixty, undefined, sixty.nx)] }), /context|row label/i)
  // A changed amount or sign, and a made-up occurrence, still refuse.
  await refuse(footArgs({ ...bColumn, requestId: 'vb-amount', amounts: ['(61.00)'] }), /disagrees|changed/i)
  await refuse(footArgs({ ...bColumn, requestId: 'vb-sign', amounts: ['60.00'] }), /disagrees|changed/i)
  await refuse(footArgs({ ...bColumn, requestId: 'vb-invented',
    sources: [{ pageId: first, hitId: 'a'.repeat(64), context: sixty.row, columnNx: sixty.nx }] }),
  /ambiguous|changed|find/i)
  // Vendor A's own column and the stated total are verified the same way.
  await refuse(footArgs({ ...bColumn, requestId: 'vb-stated-column',
    statedSource: src(sixtyA, 'Vendor A ( 60.00 )', sixtyA.nx + 0.0001) }), /column/i)
  assert.match(await call('binder_foot', footArgs({ ...bColumn, requestId: 'vb-stated-ok',
    statedSource: src(sixtyA, 'Vendor A ( 60.00 )', sixtyA.nx) })), /^FOOTS/)

  // Bank fee: a separate trailing minus, just the verified label, bare-amount nx.
  const feeArgs = (extra) => ({ pageId: second, label: 'Fee column', amounts: ['45.50 -'],
    expectedTotal: '( 125.00 )', nx: 0.5, ny: 0.3, statedSource: src(refundHit, 'Utilities refund'), ...extra })
  assert.match(await call('binder_foot', feeArgs({ requestId: 'fee-legacy',
    sources: [src(feeHit, 'Bank fee')] })), /^(FOOTS|DOES NOT FOOT)/)
  const feeFoot = await call('binder_foot', feeArgs({ requestId: 'fee-column',
    sources: [src(feeHit, 'Bank fee', feeHit.nx)] }))
  assert.match(feeFoot, /^(FOOTS|DOES NOT FOOT)/)
  const feeRows = JSON.parse(await call('binder_tape_rows', { tapeId: feeFoot.match(/Tape (tp_\d+)/)[1] }))
  assert.equal(feeRows.rows[0].sourceAvailable, true)
  assert.equal(Number(feeRows.rows[0].amount), 45.5)
  assert.equal(feeRows.rows[0].operation, '-')
  const afterFee = await call('binder_status')
  const refuseFee = async (args, pattern) => {
    assert.match(await call('binder_foot', args, true), pattern)
    assert.equal(await call('binder_status'), afterFee)
  }
  for (const wrong of [feeHit.nx + 0.00001, feeHit.nx - 0.00001, 0.9]) {
    await refuseFee(feeArgs({ requestId: `fee-wrong-${wrong}`,
      sources: [src(feeHit, 'Bank fee', wrong)] }), /column/i)
  }
  await refuseFee(feeArgs({ requestId: 'fee-no-context', sources: [src(feeHit, undefined, feeHit.nx)] }),
    /context|row label/i)
  await refuseFee(feeArgs({ requestId: 'fee-other-row', sources: [src(feeHit, 'Vendor B', feeHit.nx)] }),
    /context|row/i)
  await refuseFee(feeArgs({ requestId: 'fee-unsigned', amounts: ['45.50'],
    sources: [src(feeHit, 'Bank fee', feeHit.nx)] }), /disagrees|changed/i)
  await refuseFee(feeArgs({ requestId: 'fee-amount', amounts: ['45.51 -'],
    sources: [src(feeHit, 'Bank fee', feeHit.nx)] }), /disagrees|changed/i)
  assert.notEqual(beforeFoot, afterPositive)

  const saved = path.join(root, 'signed-binder.pdf')
  await call('binder_save', { path: saved })
  await call('binder_open', { path: saved })
  const reopenedRows = JSON.parse(await call('binder_tape_rows', { tapeId })).rows
  assert.deepEqual(reopenedRows.map((row) => row.operation), ['+', '-', '-', '-', '+', '-', '-', '-'])
  assert.deepEqual(reopenedRows.map((row) => Number(row.amount)), [250, 125, 45.5, 60, 300, 0, 15, 33])
  const again = await hitFor('125.00', 'Utilities refund')
  assert.match(await append({ hitId: again, amount: '( 125.00 )' }, true), /already on the selected tape/)
  console.log('Signed figures: extraction, picker, Find hit, agent append, save/reopen, rotation, refusals passed')
} finally {
  await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(path.dirname(profile.env.HOME), { recursive: true, force: true })
}
