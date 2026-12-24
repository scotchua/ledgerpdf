/**
 * binder_crop_pages through the public stdio MCP tools: crop, read, find, refuse,
 * save, reopen, remove, revert and send a copy. Synthetic data.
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
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-binder-crop-'))
const env = { ...process.env, ...isolatedAgentAccess(dir, [dir]).env, WPT_NO_LIVE: '1' }
const file = (name) => path.join(dir, name)
const sha = (name) => createHash('sha256').update(readFileSync(file(name))).digest('hex')
let client

function python(code, ...args) {
  const result = spawnSync(buildPython(), ['-c', code, ...args], { cwd: APP, encoding: 'utf8', timeout: 60_000 })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  return result.stdout.trim()
}
async function connect() {
  const peer = new Client({ name: 'binder-crop-acceptance', version: '1' })
  await peer.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  return peer
}
async function call(name, args = {}, error = false) {
  const reply = await client.callTool({ name, arguments: args })
  const body = reply.content.map((item) => item.text ?? '').join('\n')
  assert.equal(!!reply.isError, error, `${name}: ${body}`)
  return body
}
const boxes = (name) => JSON.parse(python(`
import json, pikepdf, sys
with pikepdf.open(sys.argv[1]) as pdf:
    print(json.dumps([[float(v) for v in page.obj.get('/CropBox', page.obj.MediaBox)] for page in pdf.pages]))
`, file(name)))
const near = (actual, wanted, label) => actual.forEach((value, index) =>
  assert.ok(Math.abs(value - wanted[index]) < 0.01, `${label}: ${actual} vs ${wanted}`))
const nx = (body) => Number(body.match(/ nx (\d+(?:\.\d+)?)/)[1])

try {
  python(`
import sys
from reportlab.pdfgen.canvas import Canvas
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
for number in (1, 2):
    c.setFont('Helvetica', 12)
    c.drawString(200, 500, 'Cash balance 125.00')
    c.drawString(20, 780, 'Fax header 77')
    c.showPage()
c.save()
`, file('source.pdf'))
  const original = sha('source.pdf')
  client = await connect()
  await call('binder_add_pdfs', { paths: [file('source.pdf')] })
  const ids = [...(await call('binder_status')).matchAll(/\b(pg_\d+)\b/g)].map((match) => match[1])
  const [first, second] = [...new Set(ids)]
  assert.ok(first && second)
  const before = nx(await call('binder_find', { pageId: first, query: 'balance' }))
  assert.match(await call('binder_find', { pageId: first, query: 'Fax' }), / nx /)

  // Asking for nothing, or for both things, is refused.
  await call('binder_crop_pages', { pageIds: [first] }, true)
  await call('binder_crop_pages', { pageIds: [first], left: 10, remove: true }, true)
  await call('binder_crop_pages', { pageIds: ['pg_99'], left: 10 }, true)
  assert.match(await call('binder_crop_pages', { pageIds: [first], left: 400, right: 400 }, true), /nothing to see/)

  const said = await call('binder_crop_pages', { pageIds: [first, second], left: 100, top: 72 })
  assert.match(said, /Cropped 2 page/)
  assert.match(said, /not redaction/)
  assert.match(await call('binder_status'), new RegExp(`${first}.*cropped`))
  // Positions run across the visible page now, and hidden words are not offered as places.
  const after = nx(await call('binder_find', { pageId: first, query: 'balance' }))
  assert.ok(Math.abs(after - (before * 612 - 100) / 512) < 1e-3, `${before} became ${after}`)
  assert.doesNotMatch(await call('binder_find', { pageId: first, query: 'Fax' }), / nx \d/)

  // A mark in the way stops a deeper crop, and nothing changes.
  await call('binder_place_mark', { pageId: first, kind: 'tick', nx: 0.1, ny: 0.1 })
  const steady = await call('binder_status')
  assert.match(await call('binder_crop_pages', { pageIds: [first, second], left: 300 }, true), /Nothing was cropped\. 1 mark on page 1/)
  assert.equal(await call('binder_status'), steady)

  // Save, reopen in a new process: cropped in the file, still removable in the binder.
  await call('binder_save', { path: file('binder.pdf') })
  near(boxes('binder.pdf')[0], [100, 0, 612, 720], 'saved binder')
  await client.close()
  client = await connect()
  await call('binder_open', { path: file('binder.pdf') })
  assert.match(await call('binder_status'), new RegExp(`${first}.*cropped`))
  assert.ok(Math.abs(nx(await call('binder_find', { pageId: first, query: 'balance' })) - after) < 1e-3)
  await call('binder_export', { output: file('copy.pdf'), flatten: true })
  near(boxes('copy.pdf')[1], [100, 0, 612, 720], 'copy for sending')
  assert.match(await call('binder_crop_pages', { pageIds: [first, second], remove: true }), /Removed the crop from 2 page/)
  assert.doesNotMatch(await call('binder_status'), /cropped/)
  assert.ok(Math.abs(nx(await call('binder_find', { pageId: first, query: 'balance' })) - before) < 1e-3)
  await call('binder_save', { path: file('whole.pdf') })
  near(boxes('whole.pdf')[0], [0, 0, 612, 792], 'the whole page is back')
  assert.equal(sha('source.pdf'), original, 'the original PDF never changes')
  console.log('PASS: binder_crop_pages')
} finally {
  await client?.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
