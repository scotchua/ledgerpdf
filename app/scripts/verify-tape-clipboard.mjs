/** Synthetic MCP fixture and optional hidden renderer clipboard regression. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'
import { buildPython } from './lib/build-python.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.dirname(APP)
const OUT_ROOT = path.join(REPO, 'spike', 'out')
mkdirSync(OUT_ROOT, { recursive: true })
const out = mkdtempSync(path.join(OUT_ROOT, 'tape-clipboard-'))
const binder = path.join(out, 'editable.pdf')
const py = spawnSync(buildPython(), ['-c', `
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
root = Path(sys.argv[1])
for name, rows in [('summary', [('Stated total', '750.00')]),
                   ('support', [('Private source row A', '600.00'), ('Private source row B', '400.00')])]:
    pdf = Canvas(str(root / (name + '.pdf')), pagesize=(612,792))
    for i, (label, amount) in enumerate(rows):
        pdf.drawString(64, 590-i*54, label)
        pdf.drawRightString(475, 590-i*54, amount)
    pdf.save()
`, out], { cwd: APP, encoding: 'utf8' })
assert.equal(py.status, 0, py.stderr)

const env = { ...process.env, ...isolatedAgentAccess(path.join(out, 'agent-profile'), [out]).env, WPT_NO_LIVE: '1' }
const transport = new StdioClientTransport({
  command: process.execPath, args: [path.join(APP, 'out', 'mcp-server.cjs')], env
})
const client = new Client({ name: 'tape-clipboard-check', version: '1' })
let manualId
let footId
let roundingId
try {
  await client.connect(transport)
  const call = async (name, args = {}, error = false) => {
    const result = await client.callTool({ name, arguments: args })
    const output = (result.content ?? []).map((part) => part.text ?? '').join('\n')
    assert.equal(!!result.isError, error, `${name}: ${output}`)
    return output
  }
  await call('binder_new')
  await call('binder_add_pdfs', { paths: [path.join(out, 'summary.pdf'), path.join(out, 'support.pdf')] })
  const ids = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.equal(ids.length, 2)
  const sources = []
  for (const amount of ['600.00', '400.00']) {
    const match = (await call('binder_find', { query: amount, pageId: ids[1] })).match(/hitId ([a-f0-9]{64})/)
    assert.ok(match, `missing printed ${amount}`)
    sources.push({ pageId: ids[1], hitId: match[1] })
  }
  const footed = await call('binder_foot', {
    pageId: ids[0], label: 'Private footing label', amounts: ['600.00', '400.00'], sources,
    expectedTotal: '750.00', nx: 0.28, ny: 0.62
  })
  assert.match(footed, /DOES NOT FOOT/)
  footId = footed.match(/Tape (tp_\d+)/)?.[1]
  assert.ok(footId)
  const exceptionId = (await call('binder_review_queue')).match(/fx_\d+/)?.[0]
  assert.ok(exceptionId)
  await call('binder_set_status', { pageId: ids[0], status: 'reviewed' })
  await call('binder_follow_up_footing_exception', {
    exceptionId, reason: 'Private follow-up /internal/client/path', by: 'QA'
  })
  await call('binder_add_tape', {
    pageId: ids[0], nx: 0.72, ny: 0.62, title: 'Private tape caption',
    entries: [{ value: 10, op: '+', note: 'Private line comment' }, 2, 3, -4]
  })
  manualId = (await call('binder_annotations')).match(/tp_\d+/g)?.find((id) => id !== footId)
  assert.ok(manualId)
  await call('binder_add_tape', {
    pageId: ids[0], nx: 0.12, ny: 0.30, entries: [1.005, 2.675]
  })
  roundingId = (await call('binder_annotations')).match(/tp_\d+/g)?.find((id) =>
    id !== footId && id !== manualId)
  assert.ok(roundingId)
  const history = await call('binder_history')
  const linked = JSON.parse(await call('binder_tape_rows', { tapeId: footId }))
  assert.deepEqual(linked, {
    tapeId: footId, pageId: ids[0], rows: [
      { line: 1, operation: '+', amount: '600', runningResult: '600.00', origin: 'linked', sourcePageId: ids[1], sourceAvailable: true, addedBy: 'agent' },
      { line: 2, operation: '+', amount: '400', runningResult: '1000.00', origin: 'linked', sourcePageId: ids[1], sourceAvailable: true, addedBy: 'agent' }
    ], total: '1000.00', expectedTotal: '750.00', statedTotalSource: 'manual', tolerance: '0.00',
    variance: '+250.00', foots: false, outstandingExceptionId: exceptionId
  })
  const manual = JSON.parse(await call('binder_tape_rows', { tapeId: manualId }))
  assert.equal(manual.pageId, ids[0])
  assert.deepEqual(manual.rows.map((row) => [row.operation, row.amount, row.origin]), [
    ['+', '10', 'manual'], ['+', '2', 'manual'], ['+', '3', 'manual'], ['-', '4', 'manual']
  ])
  assert.equal(manual.total, '11.00')
  assert.equal(manual.expectedTotal, undefined)
  assert.equal(manual.statedTotalSource, undefined)
  assert.equal(manual.outstandingExceptionId, undefined)
  const rounding = JSON.parse(await call('binder_tape_rows', { tapeId: roundingId }))
  assert.deepEqual(rounding.rows.map((row) => [row.amount, row.runningResult]), [
    ['1.005', '1.00'], ['2.675', '3.68']
  ], 'MCP uses the saved tape Math.round chain, including JS half-cent behavior')
  assert.equal(rounding.total, '3.68')
  for (const secret of ['Private source row', 'Private follow-up', '/internal/client/path',
    'Private line comment', 'Private tape caption', 'Private footing label']) {
    assert.ok(!JSON.stringify(linked).includes(secret) && !JSON.stringify(manual).includes(secret), secret)
  }
  assert.match(await call('binder_tape_rows', { tapeId: 'tp_missing' }, true), /unknown tape id/)
  assert.equal(await call('binder_history'), history, 'agent read left journal untouched')
  assert.match(await call('binder_review_queue'), /250\.00/, 'exception survives agent read')
  await call('binder_save', { path: binder })
  const manyLines = Array.from({ length: 1001 }, () => 1)
  assert.match(await call('binder_add_tape', { pageId: ids[0], nx: 0.95, ny: 0.95, entries: manyLines }, true),
    /larger than the page/)
  // Only a page tall enough to show every line can carry a tape past the read limit.
  const tall = path.join(out, 'tall.pdf')
  const made = spawnSync(buildPython(), ['-c', `
import sys
from reportlab.pdfgen.canvas import Canvas
c = Canvas(sys.argv[1], pagesize=(612, 12000))
c.drawString(72, 11900, 'Synthetic tall page')
c.save()
`, tall], { cwd: APP, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  await call('binder_add_pdfs', { paths: [tall] })
  const tallId = [...new Set((await call('binder_status')).match(/pg_\d+/g))].find((id) => !ids.includes(id))
  assert.ok(tallId)
  await call('binder_add_tape', { pageId: tallId, nx: 0.95, ny: 0.95, entries: manyLines })
  const oversizedId = (await call('binder_annotations')).match(/tp_\d+/g)?.find((id) =>
    id !== footId && id !== manualId && id !== roundingId)
  assert.ok(oversizedId)
  assert.match(await call('binder_tape_rows', { tapeId: oversizedId }, true), /1,000-row read limit/)
  const changed = path.join(out, 'changed.pdf')
  const altered = spawnSync(buildPython(), ['-c', `
import sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.pages[1].Contents = pdf.make_stream(b'BT /F1 12 Tf 300 536 Td (Changed support) Tj ET')
    pdf.save(sys.argv[2])
`, binder, changed], { cwd: APP, encoding: 'utf8' })
  assert.equal(altered.status, 0, altered.stderr)
  assert.match(await call('binder_open', { path: changed }), /source page\(s\) supporting tape figures changed/)
  const stale = JSON.parse(await call('binder_tape_rows', { tapeId: footId }))
  assert.deepEqual(stale.rows.map((row) => [row.origin, row.sourcePageId, row.sourceAvailable]), [
    ['linked', ids[1], false], ['linked', ids[1], false]
  ], 'changed source disables availability without losing saved page identity')
} finally {
  await transport.close()
}

if (process.argv.includes('--renderer')) {
  const test = spawnSync('python3', [path.join(APP, 'scripts', 'verify-tape-clipboard.py'), binder, manualId, footId, roundingId], {
    cwd: APP, encoding: 'utf8', timeout: 150_000,
    env: { ...process.env, PYTHONPATH: path.join(APP, 'scripts') }
  })
  if (test.stdout) process.stdout.write(test.stdout)
  if (test.stderr) process.stderr.write(test.stderr)
  assert.equal(test.status, 0, `Hidden renderer check failed; evidence ${out}`)
}
console.log(`PASS tape clipboard ${process.argv.includes('--renderer') ? 'MCP and hidden renderer' : 'MCP'}: ${out}`)
