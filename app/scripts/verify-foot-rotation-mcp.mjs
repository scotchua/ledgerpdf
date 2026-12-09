/**
 * Cross-foot decisions follow the PRINTED source row and column, through the public
 * stdio MCP tools only (binder_find output feeds binder_foot). Synthetic data.
 *
 * - Equal figures on one printed row foot at total turns 0/90/180/270, reached by a
 *   source /Rotate, a binder rotation, and combinations including turns that cancel.
 * - Equal figures stacked on separate printed rows always refuse, without mutation,
 *   at the same turns, even with an identical Find row and the same source x.
 * - Quarter turns need the printed position (px) beside nx; swapped, off-by-a-hair
 *   and insufficient confirmation refuse.
 * - Save, reopen and a changed source PDF; an overlap fixture that reaches the
 *   overlapping-figure refusal; unchanged legacy unsigned and signed callers.
 * Needs `npm run build:mcp` first, like the other MCP checks.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, REPO, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-foot-rotation-'))
const env = { ...process.env, ...isolatedAgentAccess(dir, [dir]).env, WPT_NO_LIVE: '1' }
const engineDir = path.join(REPO, 'engine')
let client

function python(code, ...args) {
  const result = spawnSync(buildPython(), ['-c', code, dir, ...args], { cwd: APP, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  return result.stdout.trim()
}
function engine(command) {
  const run = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: engineDir, input: JSON.stringify(command), encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: engineDir }, timeout: 60_000
  })
  assert.equal(run.status, 0, run.stderr)
  const result = JSON.parse(run.stdout)
  assert.equal(result.ok, true, JSON.stringify(result))
  return result
}
function publishedSession(file) {
  const read = spawnSync(buildPython(), ['-c', `
import json, pikepdf, sys
from workpaper_engine import session_store
with pikepdf.open(sys.argv[1]) as pdf:
    envelope = json.loads(session_store._read_catalog_attachment(pdf))
    print(json.dumps(envelope['session']))
`, file], { cwd: engineDir, encoding: 'utf8', timeout: 30_000 })
  assert.equal(read.status, 0, `${read.stderr}\n${read.stdout}`)
  return JSON.parse(read.stdout)
}
async function connect(overrides = {}) {
  const peer = new Client({ name: 'foot-rotation-acceptance', version: '1' })
  await peer.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')], env: { ...env, ...overrides } }))
  return peer
}
async function call(name, args = {}, error = false) {
  const reply = await client.callTool({ name, arguments: args })
  const body = reply.content.map((item) => item.text ?? '').join('\n')
  assert.equal(!!reply.isError, error, `${name}: ${body}`)
  return body
}
/** Everything a refused footing must leave untouched. */
const snapshot = async () => [await call('binder_status'), await call('binder_history')].join('\n--\n')
const near = (actual, wanted, label, tolerance = 3e-5) =>
  assert.ok(Math.abs(actual - wanted) <= tolerance, `${label}: ${actual} vs ${wanted}`)

// ------------------------------------------------------------------ fixtures
python(`
import sys
from pathlib import Path
import pikepdf
from reportlab.pdfgen.canvas import Canvas

folder = Path(sys.argv[1])

def sheet(name, draws, turns):
    path = folder / name
    c = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for draw in draws:
        c.setFont('Helvetica', 12)
        draw(c)
        c.showPage()
    c.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for page, turn in zip(pdf.pages, turns):
            if turn:
                page.Rotate = turn
        pdf.save(path)

def rows(c):
    # Two equal amounts in distinct columns of ONE printed row, with the stated
    # total on that row, plus a unique-row pair for legacy callers.
    c.drawString(40, 700, 'Cash on hand')
    c.drawRightString(300, 700, '500.00')
    c.drawRightString(400, 700, '500.00')
    c.drawRightString(500, 700, '1,000.00')
    c.drawString(40, 640, 'Unique item')
    c.drawRightString(300, 640, '125.00')
    c.drawString(40, 600, 'Control stated')
    c.drawRightString(400, 600, '125.00')

def stack(c, diagonal=False, signed=False):
    # Two standalone lines: identical Find row text and the same x, physically stacked.
    amount = '(500.00)' if signed else '500.00'
    c.drawRightString(300, 600, amount)
    c.drawRightString(400 if diagonal else 300, 560, amount)
    c.drawString(40, 500, 'Stack total')
    c.drawRightString(300, 500, '(1,000.00)' if signed else '1,000.00')

def signed(c):
    c.drawString(40, 700, 'Refund pair')
    c.drawString(230, 700, '( 500.00 )')
    c.drawString(380, 700, '( 500.00 )')
    c.drawString(40, 640, 'Control sum')
    c.drawString(450, 640, '( 1,000.00 )')
    c.drawString(40, 600, 'Legacy signed')
    c.drawString(300, 600, '( 125.00 )')
    c.drawString(40, 560, 'Legacy control')
    c.drawString(300, 560, '( 125.00 )')

sheet('rows.pdf', [rows] * 4, (0, 90, 180, 270))
sheet('stack.pdf', [stack] * 4, (0, 90, 180, 270))
sheet('signed.pdf', [signed] * 2, (0, 90))
sheet('diagonal.pdf', [lambda c: stack(c, diagonal=True)], [0])
sheet('signed-stack.pdf', [lambda c: stack(c, signed=True)], [0])

# A faint printed watermark lives in a page template Form drawn before the figure.
# It paints ink in the figure's own area (so the figure still validates as printed
# text) while its text box overlaps the figure's box.
c = Canvas(str(folder / 'overlap.pdf'), pagesize=(612, 792), invariant=1)
c.beginForm('Watermark', 0, 0, 612, 792)
c.setFillGray(1)
c.rect(0, 0, 612, 792, stroke=0, fill=1)
c.setFillGray(0.92)
c.setFont('Helvetica-Bold', 40)
c.drawString(240, 590, 'VOID')
c.endForm()
c.doForm('Watermark')
c.setFillGray(0)
c.setFont('Helvetica', 12)
c.drawString(40, 600, 'Stamped item')
c.drawRightString(300, 600, '310.00')
c.drawString(40, 540, 'Plain item')
c.drawRightString(300, 540, '190.00')
c.drawString(40, 480, 'Overlap control')
c.drawRightString(300, 480, '500.00')
c.showPage()
c.save()

c = Canvas(str(folder / 'work.pdf'), pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 12)
c.drawString(64, 690, 'Workpaper area')
c.showPage()
c.save()
`)
const changedFixture = (net) => python(`
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
c = Canvas(str(Path(sys.argv[1]) / 'changed.pdf'), pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 12)
c.drawString(40, 700, 'Receipts')
c.drawRightString(300, 700, '100.00')
c.drawString(40, 660, 'Payments')
c.drawRightString(300, 660, '50.00')
c.drawString(40, 620, 'Net')
c.drawRightString(300, 620, sys.argv[2])
c.showPage()
c.save()
`, net)
changedFixture('150.00')
const file = (name) => path.join(dir, name)
const sha = (name) => createHash('sha256').update(readFileSync(file(name))).digest('hex')

// -------------------------------------------------------------------- helpers
async function hits(pageId, query) {
  return (await call('binder_find', { pageId, query })).split('\n').filter((line) => line.includes('hitId '))
    .map((line) => {
      const px = line.match(/ px (\d+(?:\.\d+)?)\s+hitId/)
      return { pageId, hitId: line.match(/hitId ([a-f0-9]{64})/)[1],
        nx: Number(line.match(/ nx (\d+(?:\.\d+)?)/)[1]), px: px ? Number(px[1]) : undefined,
        row: line.split('  row ')[1] }
    })
}
const pick = (list, label) => {
  const found = list.filter((item) => item.row.includes(label))
  assert.equal(found.length, 1, `${label}: ${JSON.stringify(list)}`)
  return found[0]
}
const plain = (hit, context) => ({ pageId: hit.pageId, hitId: hit.hitId, ...(context ? { context } : {}) })
const withNx = (hit, context) => ({ ...plain(hit, context), columnNx: hit.nx })
const withBoth = (hit, context) => ({ ...withNx(hit, context), columnPx: hit.px })

const turned = new Map()
async function rotateTo(pageId, degrees) {
  const delta = (degrees - (turned.get(pageId) ?? 0) + 360) % 360
  if (delta) await call('binder_rotate_pages', { pageIds: [pageId], degrees: delta })
  turned.set(pageId, degrees)
}
let slot = 0
const place = () => { const at = slot++; return { nx: at % 2 ? 0.7 : 0.3, ny: 0.15 + (at % 15) * 0.05 } }

const kinds = {
  rows: { name: 'Rows', query: '500.00', label: 'Cash on hand', amounts: ['500.00', '500.00'],
    total: '1,000.00', totalQuery: '1,000.00', totalLabel: 'Cash on hand', text: '500.00', totalText: '1,000.00' },
  signed: { name: 'Signed', query: '500.00', label: 'Refund pair', amounts: ['(500.00)', '(500.00)'],
    total: '(1,000.00)', totalQuery: '1,000.00', totalLabel: 'Control sum', text: '(500.00)', totalText: '(1,000.00)' }
}
let workPage
const lastEquals = new Map()

/** Equal figures on one printed row, at a source turn plus a binder turn. */
async function sameRow(kind, pageId, sourceTurn, binderTurn) {
  const prior = lastEquals.get(pageId)
  const changed = (turned.get(pageId) ?? 0) !== binderTurn
  await rotateTo(pageId, binderTurn)
  if (prior && changed) {
    // A Find hit names the displayed rotation: the earlier hits are stale now.
    const before = await snapshot()
    assert.match(await call('binder_foot', { pageId: workPage, label: 'Stale', amounts: kind.amounts,
      expectedTotal: kind.total, ...place(), statedSource: plain(prior.stated, kind.totalLabel),
      sources: [withBoth(prior.left, kind.label), withBoth(prior.right, kind.label)] }, true),
    /source occurrence is ambiguous or changed/i)
    assert.equal(await snapshot(), before)
  }
  const total = (sourceTurn + binderTurn) % 360
  const quarter = total % 180 !== 0
  const tag = `${kind.name} source ${sourceTurn} binder ${binderTurn}`
  const found = (await hits(pageId, kind.query)).filter((item) => item.row.includes(kind.label))
  assert.equal(found.length, 2, tag)
  const [left, right] = found.sort((a, b) => a.px - b.px)
  assert.ok(left.px !== undefined && left.px < right.px, `${tag}: Find prints px`)
  // Display nx against printed px: the combined turn decides how they relate.
  if (total === 0) { near(left.nx, left.px, tag); near(right.nx, right.px, tag) }
  if (total === 180) { near(left.nx, 1 - left.px, tag); near(right.nx, 1 - right.px, tag) }
  if (quarter) near(left.nx, right.nx, `${tag}: one display x for the whole printed row`, 1e-4)
  else assert.notEqual(left.nx, right.nx, tag)
  const stated = pick(await hits(pageId, kind.totalQuery), kind.totalLabel)
  lastEquals.set(pageId, { left, right, stated })
  const row = kind.label
  const request = (suffix, extra = {}) => ({ pageId: workPage, label: `${kind.name} ${sourceTurn}/${binderTurn}`,
    amounts: kind.amounts, expectedTotal: kind.total, ...place(), requestId: `${tag}-${suffix}`,
    statedSource: plain(stated, kind.totalLabel), sources: [withBoth(left, row), withBoth(right, row)], ...extra })

  const before = await snapshot()
  // The shared row label alone, or one unconfirmed choice, still refuses.
  assert.match(await call('binder_foot', request('none', { sources: [plain(left, row), plain(right, row)] }), true),
    /repeats|row label/i)
  assert.match(await call('binder_foot', request('mixed', { sources: [withBoth(left, row), plain(right, row)] }), true),
    /repeats|row label/i)
  // A printed position that belongs to the other column, or is off by a hair.
  assert.match(await call('binder_foot', request('swap', { sources: [
    { ...withBoth(left, row), columnPx: right.px }, withBoth(right, row)] }), true), /printed column|columnPx/i)
  assert.match(await call('binder_foot', request('hair', { sources: [
    withBoth(left, row), { ...withBoth(right, row), columnPx: Number((right.px + 1e-5).toFixed(5)) }] }), true),
  /printed column|columnPx/i)
  // The printed position never stands alone.
  assert.match(await call('binder_foot', request('px-only', { sources: [
    { ...plain(left, row), columnPx: left.px }, withBoth(right, row)] }), true), /columnNx/i)
  // nx and px exchanged: refused wherever the two differ.
  if (Math.abs(left.nx - left.px) > 1e-3) {
    assert.match(await call('binder_foot', request('exchanged', { sources: [
      { ...plain(left, row), columnNx: left.px, columnPx: left.nx }, withBoth(right, row)] }), true), /column/i)
  }
  // The stated total's own hit is checked against its own printed position too.
  assert.match(await call('binder_foot', request('stated-px', { statedSource:
    { ...withBoth(stated, kind.totalLabel), columnPx: left.px } }), true), /printed column|columnPx/i)
  if (quarter) {
    assert.match(await call('binder_foot', request('wrong-nx', { sources: [
      { ...withBoth(left, row), columnNx: left.nx + 0.001 }, withBoth(right, row)] }), true), /column position/i)
    // Equal display x alone cannot confirm a column at a quarter turn.
    assert.match(await call('binder_foot', request('nx-only', { sources: [
      withNx(left, row), withNx(right, row)] }), true), /columnPx|quarter turn/i)
  }
  assert.equal(await snapshot(), before, `${tag}: refusals leave the binder untouched`)

  if (!quarter) {
    // Upright or half-turned: the display column is itself a printed-axis position.
    assert.match(await call('binder_foot', request('nx', { sources: [withNx(left, row), withNx(right, row)] })), /^FOOTS/)
  }
  const good = request('both')
  const footed = await call('binder_foot', good)
  assert.match(footed, /^FOOTS/, tag)
  const tapeId = footed.match(/Tape (tp_\d+)/)[1]
  assert.match(await call('binder_foot', good), new RegExp(`Already applied.*${tapeId}`))
  assert.match(await call('binder_foot', { ...good, sources: [good.sources[1], good.sources[0]] }, true),
    /already used|different/i)
  const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.match(await call('binder_foot', { ...good, sources: [
    { ...good.sources[0], columnPx: right.px }, good.sources[1]] }, true), /already used for a different footing/i)
  assert.deepEqual([rows.statedTotalSource, rows.statedSourceAvailable, rows.foots], ['linked', true, true], tag)
  assert.deepEqual(rows.rows.map((item) => item.sourceAvailable), [true, true], tag)
  return { tapeId, request: good, left, right, stated }
}

/** Equal figures stacked on separate printed rows: never footed. */
async function stacked(pageId, sourceTurn, binderTurn, variant = 'aligned') {
  await rotateTo(pageId, binderTurn)
  const total = (sourceTurn + binderTurn) % 360
  const tag = `stack source ${sourceTurn} binder ${binderTurn}`
  const found = await hits(pageId, '500.00')
  assert.equal(found.length, 2, tag)
  const [first, second] = found
  assert.notEqual(first.hitId, second.hitId)
  assert.equal(first.row, second.row, `${tag}: identical supplied Find row`)
  const signed = variant === 'signed'
  assert.equal(first.row, signed ? '(500.00)' : '500.00', tag)
  assert.ok(Number.isFinite(first.px) && Number.isFinite(second.px), tag)
  if (variant === 'diagonal') assert.notEqual(first.px, second.px, tag)
  else assert.equal(first.px, second.px, tag)
  if (total % 180 === 0 && variant !== 'diagonal') assert.equal(first.nx, second.nx, tag)
  else assert.notEqual(first.nx, second.nx, `${tag}: display x differs, but the printed row does not`)
  const stated = pick(await hits(pageId, '1,000.00'), 'Stack total')
  const row = first.row
  const ask = (sources) => call('binder_foot', { pageId: workPage, label: 'Stacked', amounts: Array(2).fill(signed ? '-500.00' : '500.00'),
    expectedTotal: signed ? '-1,000.00' : '1,000.00', ...place(), requestId: `${tag}-${slot}`, sources,
    statedSource: plain(stated, 'Stack total') }, true)
  const before = await snapshot()
  assert.match(await ask([plain(first, row), plain(second, row)]), /repeats|row label/i)
  assert.match(await ask([withNx(first, row), withNx(second, row)]), /more than one printed row|quarter turn/i)
  assert.match(await ask([withBoth(first, row), withBoth(second, row)]), /more than one printed row/i)
  assert.match(await ask([withBoth(second, row), withBoth(first, row)]), /more than one printed row/i)
  assert.match(await ask([withBoth(first, row), plain(second, row)]), /repeats|row label/i)
  assert.equal(await snapshot(), before, `${tag}: no mutation`)
}

/** Legacy callers: a unique row label, with or without the optional display column. */
async function legacy(pageId, { amount, label, labelStated }, withColumn) {
  const list = await hits(pageId, '125.00')
  const chosen = pick(list, label)
  const stated = pick(list, labelStated)
  const choose = withColumn ? withNx : plain
  const spot = place()
  const request = { pageId: workPage, label: `Legacy ${label}`.slice(0, 28), amounts: [amount], expectedTotal: amount,
    ...spot, requestId: `legacy-${slot}-${withColumn}`,
    sources: [choose(chosen, label)], statedSource: choose(stated, labelStated) }
  // A unique row label breaks the tie with or without the optional display column.
  assert.match(await call('binder_foot', request), /^FOOTS/, `${label} ${withColumn}`)
}

// Use the unturned template as the independent geometric reference. Each page
// in a fixture has the same content; only its PDF rotation differs.
async function rightFirst(kind, pages, name, sourceTurn, binderTurn) {
  const index = sourceTurn / 90
  const page = pages[index]
  await rotateTo(page, binderTurn)
  const pair = (await hits(page, kind.query)).filter(hit => hit.row.includes(kind.label))
    .sort((a, b) => b.px - a.px)
  assert.equal(pair.length, 2)
  assert.ok(pair[0].px > pair[1].px)
  const stated = pick(await hits(page, kind.totalQuery), kind.totalLabel)
  const reply = await call('binder_foot', { pageId: workPage, ...place(), label: 'Right first',
    amounts: kind.amounts, expectedTotal: kind.total, sources: pair.map(h => withBoth(h, kind.label)),
    statedSource: withBoth(stated, kind.totalLabel) })
  const tapeId = reply.match(/Tape (tp_\d+)/)[1]
  // Reverse the comparison: the selected right-hand duplicate is the stated
  // total, and the unique printed total is now the single operand.
  const reversal = { pageId: workPage, ...place(), label: 'Duplicate stated source',
    amounts: [kind.total], expectedTotal: kind.amounts[0], sources: [plain(stated, kind.totalLabel)],
    statedSource: withBoth(pair[0], kind.label) }
  const before = await snapshot()
  assert.match(await call('binder_foot', { ...reversal, statedSource: {
    ...reversal.statedSource, columnPx: pair[1].px } }, true), /printed column/i)
  assert.equal(await snapshot(), before)
  const reversed = await call('binder_foot', reversal)
  assert.match(reversed, /^DOES NOT FOOT/)
  const reversedId = reversed.match(/Tape (tp_\d+)/)[1]
  const upright = expectedWords(name, 0, kind)
  const turn = (sourceTurn + binderTurn) % 360
  assert.ok(turn === 90 || turn === 270)
  const rotated = word => {
    const [a, b, c, d] = word.box
    const box = (turn === 90 ? [1-d, a, 1-b, c] : [b, 1-c, d, 1-a]).map(v => Number(v.toFixed(5)))
    return { ...word, box }
  }
  const expected = [upright.addends[1], upright.addends[0], upright.stated].map(rotated)
  return { tapeId, check(session) {
    const tape = session.tapes.find(t => t.id === tapeId)
    assert.equal(tape.entries.length, 2)
    const linked = [...tape.entries.map(e => e.source), tape.footing.statedSource]
    linked.forEach((actual, i) => source(actual, page, index, sha(name), expected[i]))
    const comparison = session.tapes.find(t => t.id === reversedId)
    assert.equal(comparison.entries.length, 1)
    source(comparison.entries[0].source, page, index, sha(name), expected[2])
    source(comparison.footing.statedSource, page, index, sha(name), expected[0])
  } }
}
const unsignedLegacy = { amount: '125.00', label: 'Unique item', labelStated: 'Control stated' }
const signedLegacy = { amount: '(125.00)', label: 'Legacy signed', labelStated: 'Legacy control' }

const source = (value, page, index, fingerprint, expected) => {
  assert.deepEqual({ page: value.page, rect: value.rect, text: value.text,
    fingerprint: value.fingerprint, sourceIndex: value.sourceIndex },
  { page, rect: expected.box, text: expected.t, fingerprint, sourceIndex: index })
}
function expectedWords(name, pageIndex, kind) {
  const words = engine({ cmd: 'text', path: file(name), pages: [pageIndex], words: true,
    validated_pdf_words: true, expected_sha256: sha(name) }).text.pages[0].words
  const byText = (text, label) => words.filter((word) => word.t === text && word.row?.includes(label))
    .sort((a, b) => a.box[0] - b.box[0])
  const addends = byText(kind.text, kind.label)
  const stated = byText(kind.totalText, kind.totalLabel)
  assert.equal(addends.length, 2)
  assert.equal(stated.length, 1)
  return { addends, stated: stated[0] }
}
/** Exact page, text, rectangle, source index and fingerprint of both operands and the stated total. */
function verifySaved(savedFile, record, pageId, name, pageIndex, kind) {
  const session = publishedSession(savedFile)
  const tape = session.tapes.find((item) => item.id === record.tapeId)
  assert.ok(tape, `${kind.name} tape is saved`)
  assert.equal(tape.page, workPage)
  assert.equal(tape.entries.length, 2)
  const wanted = expectedWords(name, pageIndex, kind)
  const fingerprint = sha(name)
  tape.entries.forEach((entry, i) => source(entry.source, pageId, pageIndex, fingerprint, wanted.addends[i]))
  source(tape.footing.statedSource, pageId, pageIndex, fingerprint, wanted.stated)
  return JSON.stringify([tape.entries.map((entry) => entry.source), tape.footing.statedSource])
}

try {
  client = await connect()
  await call('binder_add_pdfs', { paths: ['rows', 'stack', 'signed', 'overlap', 'work', 'diagonal', 'signed-stack'].map((name) => file(`${name}.pdf`)) })
  const ids = [...(await call('binder_status')).matchAll(/^\d+\s+(pg_\d+)\b/gm)].map((found) => found[1])
  assert.equal(ids.length, 14)
  const rowsPages = ids.slice(0, 4)
  const stackPages = ids.slice(4, 8)
  const signedPages = ids.slice(8, 10)
  const overlapPage = ids[10]
  workPage = ids[11]
  for (const turn of [0, 90, 270]) {
    await stacked(ids[12], 0, turn, 'diagonal')
    await stacked(ids[13], 0, turn, 'signed')
  }

  // ---- baseline at no turn: equal unsigned and equal signed figures, then legacy callers.
  const rowsBase = await sameRow(kinds.rows, rowsPages[0], 0, 0)
  const signedBase = await sameRow(kinds.signed, signedPages[0], 0, 0)
  await legacy(rowsPages[0], unsignedLegacy, false)
  await legacy(rowsPages[0], unsignedLegacy, true)
  await legacy(signedPages[0], signedLegacy, false)
  await legacy(signedPages[0], signedLegacy, true)
  await stacked(stackPages[0], 0, 0)

  // ---- LPDF-CF-3: save, then verify every operand and the stated total exactly.
  const saved = file('cross-foot.pdf')
  await call('binder_save', { path: saved })
  verifySaved(saved, rowsBase, rowsPages[0], 'rows.pdf', 0, kinds.rows)
  verifySaved(saved, signedBase, signedPages[0], 'signed.pdf', 0, kinds.signed)
  // Signed operands span their sign tokens: the rectangle is wider than the bare amount.
  const signedSession = publishedSession(saved).tapes.find((item) => item.id === signedBase.tapeId)
  assert.deepEqual(signedSession.entries.map((entry) => [entry.source.text, entry.op, entry.value]),
    [['(500.00)', '-', 500], ['(500.00)', '-', 500]])
  assert.notDeepEqual(signedSession.entries[0].source.rect, signedSession.entries[1].source.rect)

  // ---- a source /Rotate alone: 90, 180, 270 (the page itself is turned, not the binder).
  for (const sourceTurn of [90, 180, 270]) {
    await sameRow(kinds.rows, rowsPages[sourceTurn / 90], sourceTurn, 0)
    await stacked(stackPages[sourceTurn / 90], sourceTurn, 0)
  }
  // Optional display column on a unique row still works at a quarter turn, without px.
  await legacy(rowsPages[1], unsignedLegacy, true)
  await legacy(rowsPages[1], unsignedLegacy, false)

  // ---- binder rotation alone, and every combination including turns that cancel.
  for (const [sourceTurn, binderTurn] of [[0, 90], [0, 270], [0, 180], [90, 270], [270, 90], [90, 90], [180, 90], [90, 180]]) {
    await sameRow(kinds.rows, rowsPages[sourceTurn / 90], sourceTurn, binderTurn)
    await stacked(stackPages[sourceTurn / 90], sourceTurn, binderTurn)
  }
  // ---- LPDF-CF-4: equal signed amounts on one row, distinct sources, turned pages.
  for (const [sourceTurn, binderTurn] of [[0, 90], [90, 0], [90, 270], [0, 180], [0, 270]]) {
    await sameRow(kinds.signed, signedPages[sourceTurn / 90], sourceTurn, binderTurn)
  }
  await legacy(signedPages[0], signedLegacy, true)

  // ---- LPDF-CF-6: the overlap fixture reaches the overlapping-figure refusal itself.
  for (const turn of [0, 90]) {
    await rotateTo(overlapPage, turn)
    const stamped = pick(await hits(overlapPage, '310.00'), 'Stamped item')
    const plainItem = pick(await hits(overlapPage, '190.00'), 'Plain item')
    const control = pick(await hits(overlapPage, '500.00'), 'Overlap control')
    const overlapRequest = (extra) => ({ pageId: workPage, label: 'Overlap', amounts: ['310.00', '190.00'],
      expectedTotal: '500.00', ...place(), statedSource: plain(control), ...extra })
    const beforeOverlap = await snapshot()
    assert.match(await call('binder_foot', overlapRequest({ requestId: 'overlap-column-' + turn,
      sources: [withBoth(stamped, 'Stamped item'), plain(plainItem)] }), true),
    /overlaps other page text/i)
    assert.equal(await snapshot(), beforeOverlap)
    // The same figure, without the optional column, is a validated printed figure
    // and foots: the refusal above is about the overlap, not a bad fixture.
    assert.match(await call('binder_foot', overlapRequest({ requestId: 'overlap-control-' + turn,
      sources: [plain(stamped), plain(plainItem)] })), /^FOOTS/)
  }

  const rotatedRecords = []
  for (const [kind, pages, name] of [[kinds.rows, rowsPages, 'rows.pdf'], [kinds.signed, signedPages, 'signed.pdf']]) {
    rotatedRecords.push(await rightFirst(kind, pages, name, 90, 0), await rightFirst(kind, pages, name, 0, 270))
  }
  const rotatedSave = file('quarter-turned-evidence.pdf')
  await call('binder_save', { path: rotatedSave })
  const rotatedSession = publishedSession(rotatedSave)
  rotatedRecords.forEach(record => record.check(rotatedSession))

  // ---- LPDF-CF-5: a changed source PDF fails without any mutation.
  await call('binder_add_pdfs', { paths: [file('changed.pdf')] })
  const changedPage = [...(await call('binder_status')).matchAll(/^\d+\s+(pg_\d+)\b/gm)].map((found) => found[1]).pop()
  await rotateTo(changedPage, 90)
  const receipts = pick(await hits(changedPage, '100.00'), 'Receipts')
  const payments = pick(await hits(changedPage, '50.00'), 'Payments')
  const net = pick(await hits(changedPage, '150.00'), 'Net')
  const changedRequest = { pageId: workPage, label: 'Changed source', amounts: ['100.00', '50.00'],
    expectedTotal: '150.00', ...place(), requestId: 'changed-source',
    sources: [withBoth(receipts, 'Receipts'), withBoth(payments, 'Payments')], statedSource: withBoth(net, 'Net') }
  python(`
import pikepdf, sys
from pathlib import Path
path = Path(sys.argv[1]) / 'changed.pdf'
with pikepdf.open(path, allow_overwriting_input=True) as pdf:
    pdf.pages[0].Rotate = 90
    pdf.save(path)
`)
  const beforeChanged = await snapshot()
  assert.match(await call('binder_foot', changedRequest, true), /source file changed|reimport/i)
  assert.equal(await snapshot(), beforeChanged)
  changedFixture('151.00')
  assert.match(await call('binder_foot', changedRequest, true), /source file changed|reimport/i)
  assert.equal(await snapshot(), beforeChanged)

  // Reopen the snapshot taken after both signed and unsigned rotated tapes were made.
  const resaved = file('cross-foot-reopened.pdf')
  await client.close()
  client = await connect()
  await call('binder_open', { path: rotatedSave })
  for (const record of rotatedRecords) {
    const read = JSON.parse(await call('binder_tape_rows', { tapeId: record.tapeId }))
    assert.deepEqual([read.statedTotalSource, read.statedSourceAvailable, read.foots], ['linked', true, true])
    assert.deepEqual(read.rows.map((item) => item.sourceAvailable), [true, true])
  }
  await call('binder_save', { path: resaved })
  const reopened = publishedSession(resaved)
  rotatedRecords.forEach(record => record.check(reopened))
  // Exercise an older sidecar wire response. Find uses the current response;
  // only the digest-bound evidence reads lose their source rotation.
  if (process.platform !== 'win32') {
    python(`
import os, sys
from pathlib import Path
proxy = Path(sys.argv[1]) / 'legacy-engine'
proxy.write_text('#!' + sys.executable + '\\n' + """import json, subprocess, sys
request = json.load(sys.stdin)
result = subprocess.run([sys.executable, *sys.argv[1:]], input=json.dumps(request),
                        capture_output=True, text=True, check=True)
reply = json.loads(result.stdout)
if request.get('cmd') == 'text' and request.get('expected_sha256'):
    for page in reply['text']['pages']:
        page.pop('source_rotate', None)
print(json.dumps(reply))
""")
os.chmod(proxy, 0o700)
`)
    await client.close()
    client = await connect({ WPT_ENGINE_PYTHON: file('legacy-engine') })
    await call('binder_add_pdfs', { paths: [file('rows.pdf')] })
    const pg = (await call('binder_status')).match(/^\d+\s+(pg_\d+)\b/m)[1]
    const pair = await hits(pg, '500.00')
    assert.equal(pair.length, 2)
    assert.ok(pair.every(h => Number.isFinite(h.px)))
    const before = await snapshot()
    assert.match(await call('binder_foot', { pageId: pg, label: 'No verified rotation',
      amounts: ['500.00', '500.00'], expectedTotal: '1000.00', ...place(),
      sources: pair.map(h => withNx(h, 'Cash on hand')) }, true), /rotation could not be verified/i)
    assert.equal(await snapshot(), before)
  }
  console.log('binder_foot printed row and column acceptance: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
