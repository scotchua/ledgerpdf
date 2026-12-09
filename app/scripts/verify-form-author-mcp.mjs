/** Public MCP acceptance for authoring blank form fields. Synthetic PDFs only. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync,
  realpathSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-author-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-author-denied-'))
const profile = isolatedAgentAccess(root, [root])
const source = path.join(root, 'static.pdf')
const outside = path.join(deniedRoot, 'static.pdf')
const output = path.join(root, 'static-authored.pdf')
const gateEngine = path.join(root, 'delayed-engine.py')
const digest = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], pagesize=(612,792), invariant=1)
for n in (1, 2):
    c.drawString(72, 740, 'Synthetic static page %d' % n)
    c.rect(60, 100, 200, 40)
    c.showPage()
c.save()
`, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  if (process.platform !== 'win32') {
    writeFileSync(gateEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
names = [row.get('name') for row in (command.get('fields') or [])]
if command.get('cmd') == 'form_author_apply' and 'Race box' in names:
    root = pathlib.Path(${JSON.stringify(root)})
    (root / 'gate-ready').write_text('ready')
    deadline = time.monotonic() + 15
    while not (root / 'gate-go').exists():
        if time.monotonic() > deadline: raise TimeoutError('author gate not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(gateEngine, 0o700)
  }
  const original = readFileSync(source)
  client = new Client({ name: 'verify-form-author', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...profile.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: gateEngine }) } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['form_author_preview', 'form_author_apply', 'form_fields',
    'form_fill_preview', 'form_fill_apply', 'form_batch_preview', 'form_batch_apply']) {
    assert(names.includes(name), name)
  }
  async function call(name, args) {
    let reply
    try {
      reply = await client.callTool({ name, arguments: args })
    } catch (error) {
      return { error: true, body: String(error?.message ?? error), content: [] }
    }
    const content = reply.content ?? []
    const body = content.map((part) => part.text ?? '').join('\n')
    assert(!/page_png|pagePng|base64|traceback|iVBORw0KGgo/i.test(body),
      `private render or traceback crossed MCP text: ${body}`)
    return { error: !!reply.isError, body, content }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return { ...parsed.result, content: reply.content }
  }
  async function denied(name, args, reason) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${reason}: ${reply.body}`)
    return reply.body
  }
  const binderBefore = (await call('binder_status', {})).body
  const text = { kind: 'text', name: 'Client name', pageNumber: 1, rect: [0.1, 0.1, 0.4, 0.04] }
  const box = { kind: 'checkbox', name: 'Agree', pageNumber: 1, rect: [0.1, 0.2, 0.04, 0.03] }
  const second = { kind: 'checkbox', name: 'Second page box', pageNumber: 2, rect: [0.3, 0.3, 0.05, 0.04] }
  const fields = [text, box, second]
  const base = { path: source, expectedSha256: digest(source), fields, previewPageNumber: 1 }

  await denied('form_author_preview', { ...base, path: outside }, 'outside source')
  await denied('form_author_preview', { ...base, expectedSha256: '0'.repeat(64) }, 'stale source')
  await denied('form_author_preview', { ...base, fields: [] }, 'empty plan')
  await denied('form_author_preview', { ...base, fields: [text, { ...box, name: text.name }] }, 'duplicate names')
  await denied('form_author_preview', { ...base, fields: [{ ...text, name: 'a.b' }] }, 'dotted name')
  await denied('form_author_preview', { ...base, fields: [{ ...text, kind: 'radio' }] }, 'unknown kind')
  await denied('form_author_preview', { ...base, fields: [{ ...text, extra: 1 }] }, 'extra key')
  await denied('form_author_preview', { ...base, fields: [{ ...text, rect: [0.8, 0.1, 0.4, 0.04] }] }, 'rect off page')
  await denied('form_author_preview', { ...base, fields: [{ ...text, rect: [0.1, 0.1, 0.01, 0.01] }] }, 'tiny rect')
  await denied('form_author_preview', { ...base, fields: [text, { ...box, rect: [0.2, 0.11, 0.04, 0.02] }] }, 'overlap')
  await denied('form_author_preview', { ...base, fields: [{ ...text, pageNumber: 3 }] }, 'page past end')
  await denied('form_author_preview', { ...base, previewPageNumber: 0 }, 'preview page zero')
  await denied('form_author_preview', { ...base, previewPageNumber: 3 }, 'preview page past end')
  await denied('form_author_preview', { ...base, fields: Array.from({ length: 101 }, (_, i) =>
    ({ ...box, name: `Box ${i}`, rect: [0.01, 0.002 * i, 0.02, 0.001] })) }, 'over 100 fields')
  assert(readFileSync(source).equals(original), 'failed preview changed original')

  const preview = await success('form_author_preview', base)
  assert.equal(preview.sourceSha256, base.expectedSha256)
  assert.equal(preview.pageCount, 2)
  assert.equal(preview.previewPageNumber, 1)
  assert.deepEqual(preview.fields, fields)
  assert.match(preview.previewId, /^[0-9a-f]{64}$/)
  const image = preview.content.find((part) => part.type === 'image')
  assert(image && image.mimeType === 'image/png', 'preview returned no PNG image part')
  const png = Buffer.from(image.data, 'base64')
  assert(png.subarray(0, 8).equals(PNG) && png.length <= 1_500_000, 'preview PNG is not a bounded PNG')
  assert(!('page_png' in preview) && !('pagePng' in preview))
  const other = await success('form_author_preview', { ...base, previewPageNumber: 2 })
  assert.equal(other.previewId, preview.previewId)
  assert.notEqual(other.content.find((part) => part.type === 'image').data, image.data)
  assert(readFileSync(source).equals(original), 'preview changed original')

  const apply = { ...base, previewId: preview.previewId, output }
  await denied('form_author_apply', { ...apply, fields: [second, text, box] }, 'reordered plan')
  await denied('form_author_apply', { ...apply, fields: [text, box] }, 'altered plan')
  await denied('form_author_apply', { ...apply, previewId: 'wrong' }, 'stale preview')
  await denied('form_author_apply', { ...apply, path: outside }, 'outside source')
  await denied('form_author_apply', { ...apply, output: path.join(deniedRoot, 'denied.pdf') }, 'outside output')
  await denied('form_author_apply', { ...apply, output: source }, 'source as output')
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [] }))
  await denied('form_author_apply', apply, 'revoked source and output grant')
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% changed source\n')]))
  await denied('form_author_apply', apply, 'changed source bytes after preview')
  writeFileSync(source, original)
  assert(!existsSync(output), 'failed plan left a visible artifact')
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'existing')
  await denied('form_author_apply', { ...apply, output: collision }, 'output collision')
  assert.equal(readFileSync(collision, 'utf8'), 'existing')

  const result = await success('form_author_apply', apply)
  assert.equal(result.outputPath, realpathSync(output))
  assert.equal(result.outputSha256, digest(output))
  assert.equal(result.pageCount, 2)
  assert.equal(result.previewId, preview.previewId)
  assert.deepEqual(result.fields, fields)
  assert(!result.content.some((part) => part.type === 'image'), 'apply returned an image')
  assert(readFileSync(source).equals(original), 'source PDF changed')
  await denied('form_author_apply', apply, 'reused output')

  const first = await success('form_fields', { path: output, pageNumber: 1 })
  const next = await success('form_fields', { path: output, pageNumber: 2 })
  const field = (listing, label) => {
    const found = listing.fields.find((item) => item.label === label)
    assert(found, `missing ${label}`)
    return found
  }
  assert.equal(field(first, 'Client name').kind, 'text')
  assert.equal(field(first, 'Client name').value, '')
  assert.equal(field(first, 'Agree').kind, 'checkbox')
  assert.equal(field(first, 'Agree').value, false)
  assert.equal(field(next, 'Second page box').value, false)
  assert(field(first, 'Client name').rect.every((v, i) => Math.abs(v - text.rect[i]) < 1e-5))

  const filled = path.join(root, 'static-filled.pdf')
  const fillArgs = { path: output, pageNumber: 1, fieldId: field(first, 'Client name').id,
    sourceSha256: first.source_sha256, value: 'Acme Co' }
  const fillPreview = await success('form_fill_preview', fillArgs)
  await success('form_fill_apply', { ...fillArgs, previewId: fillPreview.preview_id, output: filled })
  const reread = await success('form_fields', { path: filled, pageNumber: 1 })
  assert.equal(field(reread, 'Client name').value, 'Acme Co')
  assert.equal(field(reread, 'Agree').value, false)

  const batchFilled = path.join(root, 'static-batch.pdf')
  const plan = [
    { pageNumber: 1, fieldId: field(first, 'Client name').id, value: 'Acme Co' },
    { pageNumber: 1, fieldId: field(first, 'Agree').id, value: true },
    { pageNumber: 2, fieldId: field(next, 'Second page box').id, value: true }
  ]
  const batch = { path: output, sourceSha256: first.source_sha256, changes: plan }
  const batchPreview = await success('form_batch_preview', batch)
  await success('form_batch_apply', { ...batch, previewId: batchPreview.preview_id, output: batchFilled })
  const done1 = await success('form_fields', { path: batchFilled, pageNumber: 1 })
  const done2 = await success('form_fields', { path: batchFilled, pageNumber: 2 })
  assert.equal(field(done1, 'Client name').value, 'Acme Co')
  assert.equal(field(done1, 'Agree').value, true)
  assert.equal(field(done2, 'Second page box').value, true)

  if (process.platform !== 'win32') {
    const raceFields = [{ ...box, name: 'Race box', rect: [0.5, 0.5, 0.05, 0.04] }]
    const race = { ...base, fields: raceFields }
    const racePreview = await success('form_author_preview', race)
    const raceOutput = path.join(root, 'grant-race.pdf')
    const pending = call('form_author_apply', { ...race, previewId: racePreview.previewId, output: raceOutput })
    for (let n = 0; n < 500 && !existsSync(path.join(root, 'gate-ready')); n++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(path.join(root, 'gate-ready')), 'engine did not reach the controlled grant race')
    writeFileSync(profile.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), 'go')
    const revoked = await pending
    assert(revoked.error, `revoked grant published authored fields: ${revoked.body}`)
    assert(!existsSync(raceOutput), 'revoked grant left a public output')
    writeFileSync(profile.rootsFile, JSON.stringify({ roots: [root] }))
  }
  assert.equal((await call('binder_status', {})).body, binderBefore,
    'form authoring unexpectedly changed the open binder')
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private staged form copy was left behind')
  console.log('Public form author MCP: plan validation, PNG placement preview, exact token, access and source guards, fill/save/reopen and no-mutation failures OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
