import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

// Synthetic data only. Measured case: two equal whole amounts on one printed
// row share the row label, so binder_foot could not tell them apart without an
// optional, explicitly confirmed column position (the nx printed by binder_find).
const folder = mkdtempSync(path.join(tmpdir(), 'wpt-foot-column-'))
const env = { ...process.env, ...isolatedAgentAccess(folder, [folder]).env, WPT_NO_LIVE: '1' }
let client
function python(code, ...args) {
  const result = spawnSync(buildPython(), ['-c', code, folder, ...args],
    { cwd: APP, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr || result.stdout)
}
async function call(name, args = {}, error = false) {
  const reply = await client.callTool({ name, arguments: args })
  const body = reply.content.map(item => item.text).join('\n')
  assert.equal(!!reply.isError, error, `${name}: ${body}`)
  return body
}
async function hits(pageId, query) {
  const lines = (await call('binder_find', { pageId, query })).split('\n')
    .filter(line => line.includes('hitId '))
  return lines.map(line => ({ pageId, hitId: line.match(/hitId ([a-f0-9]{64})/)[1],
    nx: Number(line.match(/ nx (\d+(?:\.\d+)?)/)[1]), row: line.split('  row ')[1] }))
}
const pick = (list, row, index = 0) => {
  const found = list.filter(item => item.row.includes(row))
  assert.ok(found[index], `${row}: ${JSON.stringify(list)}`)
  return found[index]
}
const choice = (item, context, withColumn = true) => ({ pageId: item.pageId, hitId: item.hitId,
  ...(context ? { context } : {}), ...(withColumn ? { columnNx: item.nx } : {}) })

try {
  python(`
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
pdf = Path(sys.argv[1]) / 'columns.pdf'
c = Canvas(str(pdf), pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 12)
def row(y, label, cells):
    c.drawString(40, y, label)
    for x, amount in cells:
        c.drawRightString(x, y, amount)
row(700, 'Cash on hand', [(300, '500.00'), (400, '500.00'), (500, '1,000.00')])
row(660, 'Accrual', [(300, '250.00'), (400, '250.00')])
row(640, 'Accrual', [(300, '250.00'), (400, '250.00')])
row(600, 'Overlap', [(300, '75.00'), (318, '75.00')])
row(560, 'Unique item', [(300, '125.00')])
row(540, 'Other item', [(350, '125.00')])
row(520, 'Control stated', [(400, '125.00')])
c.showPage()
c.drawString(64, 690, 'Workpaper area')
c.save()
`)
  client = new Client({ name: 'foot-column-acceptance', version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  await call('binder_add_pdfs', { paths: [path.join(folder, 'columns.pdf')] })
  const [evidence, workpaper] = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.ok(evidence && workpaper)

  const five = await hits(evidence, '500.00')
  const [left, right] = [pick(five, 'Cash on hand', 0), pick(five, 'Cash on hand', 1)]
  assert.notEqual(left.hitId, right.hitId)
  assert.ok(left.nx < right.nx)
  assert.equal(left.row, right.row)
  const total = pick(await hits(evidence, '1,000.00'), 'Cash on hand')
  const base = { pageId: workpaper, label: 'Cash columns', amounts: ['500.00', '500.00'],
    expectedTotal: '1,000.00', nx: .55, ny: .30, requestId: 'column-foot' }
  const row = 'Cash on hand'
  const good = { ...base, sources: [choice(left, row), choice(right, row)], statedSource: choice(total, row, false) }

  const before = await call('binder_status')
  // Without the optional column the shared row label still refuses.
  assert.match(await call('binder_foot', { ...base,
    sources: [choice(left, row, false), choice(right, row, false)], statedSource: total }, true), /repeats|row label/i)
  assert.match(await call('binder_foot', { ...base, sources: [choice(left, row, false), choice(right, row)],
    statedSource: total }, true), /repeats|row label/i)
  // Missing, wrong or non-matching context.
  assert.match(await call('binder_foot', { ...good,
    sources: [choice(left), choice(right, row)] }, true), /context|row label/i)
  assert.match(await call('binder_foot', { ...good,
    sources: [choice(left, 'Prepaid'), choice(right, row)] }, true), /context|row/i)
  // Wrong column: swapped, off by a hair, the other hit's, outside the box.
  assert.match(await call('binder_foot', { ...good, sources: [
    { ...choice(left, row), columnNx: right.nx }, choice(right, row)] }, true), /column/i)
  assert.match(await call('binder_foot', { ...good, sources: [
    { ...choice(left, row), columnNx: left.nx + .0001 }, choice(right, row)] }, true), /column/i)
  assert.match(await call('binder_foot', { ...good, sources: [
    choice(left, row), { ...choice(right, row), columnNx: left.nx }] }, true), /column/i)
  assert.match(await call('binder_foot', { ...good, sources: [
    choice(left, row), { ...choice(right, row), columnNx: .9 }] }, true), /column/i)
  await call('binder_foot', { ...good, sources: [
    choice(left, row), { ...choice(right, row), columnNx: 1.5 }] }, true)
  // A column that does not describe the stated total's own hit.
  assert.match(await call('binder_foot', { ...good,
    statedSource: { ...choice(total, row), columnNx: left.nx } }, true), /column/i)
  // The stated total never doubles as an addend.
  assert.match(await call('binder_foot', { ...good, amounts: ['500.00'], expectedTotal: '500.00',
    sources: [choice(left, row)], statedSource: choice(left, row) }, true), /reuse|counted twice/i)
  assert.match(await call('binder_foot', { ...good, sources: [choice(left, row), choice(left, row)] }, true),
    /twice|distinct/i)
  // Same label on two printed rows is not one physical row.
  const accrual = await hits(evidence, '250.00')
  const accrued = [pick(accrual, 'Accrual', 0), pick(accrual, 'Accrual', 1)]
  assert.match(await call('binder_foot', { ...good, amounts: ['250.00', '250.00'],
    sources: accrued.map(item => choice(item, 'Accrual')), statedSource: choice(total, row, false),
    expectedTotal: '1,000.00' }, true), /row|column|unique|repeats/i)
  // Overlapping printed tokens: public Find offers no selectable hit, so there
  // is nothing to confirm, and a made-up hit ID refuses at the boundary.
  const overlap = await hits(evidence, '75.00')
  assert.equal(overlap.length, 0)
  const invented = { pageId: evidence, hitId: 'a'.repeat(64), context: 'Overlap', columnNx: .49020 }
  assert.match(await call('binder_foot', { ...good, amounts: ['75.00', '75.00'], expectedTotal: '1,000.00',
    sources: [invented, { ...invented, hitId: 'b'.repeat(64) }] }, true), /ambiguous|changed|find/i)
  // A column one millionth beyond the exact printed nx is refused.
  assert.match(await call('binder_foot', { ...good, sources: [
    { ...choice(left, row), columnNx: left.nx + .000001 }, choice(right, row)] }, true), /column/i)
  // Changed amount or sign still disagrees with the verified token.
  assert.match(await call('binder_foot', { ...good, amounts: ['500.00', '-500.00'] }, true), /disagrees/i)
  assert.equal(await call('binder_status'), before)

  // The measured case now foots, and is idempotent under its request ID.
  const footed = await call('binder_foot', good)
  assert.match(footed, /^FOOTS/)
  const tapeId = footed.match(/Tape (tp_\d+)/)[1]
  assert.match(await call('binder_foot', good), new RegExp(`Already applied.*${tapeId}`))
  const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([rows.statedTotalSource, rows.foots], ['linked', true])
  // Same request ID with a different column choice is a different footing.
  assert.match(await call('binder_foot', { ...good, sources: [choice(right, row), choice(left, row)] }, true),
    /already used|different/i)

  // Existing unique-row behavior is preserved, with or without the new field.
  const oneTwentyFive = await hits(evidence, '125.00')
  const unique = pick(oneTwentyFive, 'Unique item')
  const other = pick(oneTwentyFive, 'Other item')
  const stated = pick(oneTwentyFive, 'Control stated')
  const legacy = { pageId: workpaper, label: 'Legacy unique', amounts: ['125.00'], expectedTotal: '125.00',
    nx: .55, ny: .62, requestId: 'legacy-unique', sources: [choice(unique, 'Unique item', false)],
    statedSource: choice(stated, 'Control stated', false) }
  const corroborated = { ...legacy, label: 'Corroborated unique', ny: .80, requestId: 'confirmed-unique',
    sources: [choice(unique, 'Unique item')], statedSource: choice(stated, 'Control stated') }
  const beforeUnique = await call('binder_status')
  assert.match(await call('binder_foot', { ...corroborated,
    sources: [{ ...choice(unique, 'Unique item'), columnNx: other.nx }] }, true), /column/i)
  assert.match(await call('binder_foot', { ...corroborated,
    sources: [choice(unique, 'Other item')] }, true), /context|row/i)
  assert.match(await call('binder_foot', { ...corroborated,
    sources: [choice(unique, undefined)] }, true), /context|row label/i)
  assert.equal(await call('binder_status'), beforeUnique)
  assert.match(await call('binder_foot', legacy), /^FOOTS/)
  assert.match(await call('binder_foot', corroborated), /^FOOTS/)
  console.log('binder_foot column position MCP acceptance: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(folder, { recursive: true, force: true })
}
