/** Public MCP acceptance for one atomic, ordered form packet. Synthetic PDFs only. */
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-batch-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-batch-denied-'))
const profile = isolatedAgentAccess(root, [root])
const source = path.join(root, 'packet.pdf')
const outside = path.join(deniedRoot, 'packet.pdf')
const output = path.join(root, 'packet-filled.pdf')
const gateEngine = path.join(root, 'delayed-engine.py')
const digest = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], pagesize=(612,792), invariant=1)
c.drawString(72,740,'Synthetic packet page one')
c.acroForm.textfield(name='First',tooltip='First',x=72,y=650,width=220,height=28,value='Alpha',forceBorder=True)
c.acroForm.textfield(name='Control',tooltip='Control',x=72,y=580,width=220,height=28,value='Keep',forceBorder=True)
c.showPage()
c.drawString(72,740,'Synthetic packet page two')
c.acroForm.textfield(name='Second',tooltip='Second',x=72,y=650,width=220,height=28,value='Beta',forceBorder=True)
c.acroForm.checkbox(name='Ready',tooltip='Ready',x=72,y=580,buttonStyle='check',checked=False,forceBorder=True)
c.save()
`, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  if (process.platform !== 'win32') {
    writeFileSync(gateEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
changes = command.get('changes') or []
if command.get('cmd') == 'form_batch_apply' and changes and changes[0].get('value') == 'Race first':
    root = pathlib.Path(${JSON.stringify(root)})
    (root / 'gate-ready').write_text('ready')
    deadline = time.monotonic() + 15
    while not (root / 'gate-go').exists():
        if time.monotonic() > deadline: raise TimeoutError('batch form gate not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(gateEngine, 0o700)
  }
  const original = readFileSync(source)
  client = new Client({ name: 'verify-form-batch', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...profile.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: gateEngine }) } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['form_fields', 'form_fill_preview', 'form_fill_apply',
    'form_batch_preview', 'form_batch_apply']) assert(names.includes(name), name)
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/page_png|before_png|after_png|PNG_BASE64|traceback|\/private\/tmp\/.*\.png/i.test(body),
      `private render or traceback crossed MCP: ${body}`)
    return { error: !!reply.isError, body }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function denied(name, args, reason) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${reason}: ${reply.body}`)
    return reply.body
  }
  const binderBefore = (await call('binder_status', {})).body
  const first = await success('form_fields', { path: source, pageNumber: 1 })
  const second = await success('form_fields', { path: source, pageNumber: 2 })
  assert.equal(first.source_sha256, digest(source))
  assert.equal(second.source_sha256, first.source_sha256)
  const field = (listing, label) => {
    const found = listing.fields.find((item) => item.label === label)
    assert(found, `missing ${label}`)
    return found
  }
  const plan = [
    { pageNumber: 1, fieldId: field(first, 'First').id, value: 'Changed first' },
    { pageNumber: 2, fieldId: field(second, 'Second').id, value: 'Changed second' },
    { pageNumber: 2, fieldId: field(second, 'Ready').id, value: true }
  ]
  const base = { path: source, sourceSha256: first.source_sha256, changes: plan }
  await denied('form_batch_preview', { ...base, path: outside }, 'outside source')
  await denied('form_batch_preview', { ...base, sourceSha256: '0'.repeat(64) }, 'stale source')
  await denied('form_batch_preview', { ...base, changes: [plan[0], plan[0]] }, 'duplicate plan')
  await denied('form_batch_preview', { ...base, changes: Array.from({ length: 25 }, (_, i) =>
    ({ pageNumber: 1, fieldId: `synthetic-${i}`, value: 'x' })) }, 'over 24 changes')
  const badMiddle = { ...base, changes: [plan[0], { ...plan[1], value: true }, plan[2]] }
  await denied('form_batch_preview', badMiddle, 'wrong middle field type')
  assert(readFileSync(source).equals(original), 'failed preview changed original')
  const preview = await success('form_batch_preview', base)
  assert.equal(preview.source_sha256, first.source_sha256)
  assert.equal(preview.page_count, 2)
  assert.equal(preview.changes.length, 3)
  assert.deepEqual(preview.changes.map((change) => [change.pageNumber, change.fieldId, change.after]),
    plan.map((change) => [change.pageNumber, change.fieldId, change.value]))
  assert.deepEqual(preview.changes.map((change) => change.before), ['Alpha', 'Beta', false])
  assert(preview.changes.every((change) => change.rect.every(Number.isFinite)))
  assert(!('before_png' in preview) && !('after_png' in preview))
  const apply = { ...base, previewId: preview.preview_id, output }
  await denied('form_batch_apply', { ...apply, changes: [plan[1], plan[0], plan[2]] }, 'reordered plan')
  await denied('form_batch_apply', { ...apply, changes: [plan[0], plan[2]] }, 'altered plan')
  await denied('form_batch_apply', { ...apply, previewId: 'wrong' }, 'stale preview')
  await denied('form_batch_apply', { ...apply, changes: badMiddle.changes }, 'bad middle change')
  await denied('form_batch_apply', { ...apply, path: outside }, 'outside source')
  await denied('form_batch_apply', { ...apply, output: path.join(deniedRoot, 'denied.pdf') }, 'outside output')
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [] }))
  await denied('form_batch_apply', apply, 'revoked source and output grant')
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% changed source\n')]))
  await denied('form_batch_apply', apply, 'changed source bytes after preview')
  writeFileSync(source, original)
  assert(!existsSync(output), 'failed plan left a visible artifact')
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'existing')
  await denied('form_batch_apply', { ...apply, output: collision }, 'output collision')
  assert.equal(readFileSync(collision, 'utf8'), 'existing')
  const result = await success('form_batch_apply', apply)
  assert.equal(result.output_path, realpathSync(output))
  assert.equal(result.output_sha256, digest(output))
  assert.equal(result.preview_id, preview.preview_id)
  assert.deepEqual(result.changes, preview.changes)
  assert(readFileSync(source).equals(original), 'source PDF changed')
  const reread1 = await success('form_fields', { path: output, pageNumber: 1 })
  const reread2 = await success('form_fields', { path: output, pageNumber: 2 })
  assert.equal(field(reread1, 'First').value, 'Changed first')
  assert.equal(field(reread1, 'Control').value, 'Keep')
  assert.equal(field(reread2, 'Second').value, 'Changed second')
  assert.equal(field(reread2, 'Ready').value, true)
  await denied('form_batch_apply', apply, 'reused output')
  if (process.platform !== 'win32') {
    const race = { ...base, changes: [{ ...plan[0], value: 'Race first' }, plan[1], plan[2]] }
    const racePreview = await success('form_batch_preview', race)
    const raceOutput = path.join(root, 'grant-race.pdf')
    const pending = call('form_batch_apply', {
      ...race, previewId: racePreview.preview_id, output: raceOutput
    })
    for (let n = 0; n < 500 && !existsSync(path.join(root, 'gate-ready')); n++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(path.join(root, 'gate-ready')), 'engine did not reach the controlled grant race')
    writeFileSync(profile.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), 'go')
    const revoked = await pending
    assert(revoked.error, `revoked grant published a form packet: ${revoked.body}`)
    assert(!existsSync(raceOutput), 'revoked grant left a public output')
    writeFileSync(profile.rootsFile, JSON.stringify({ roots: [root] }))
  }
  const single = await success('form_fill_preview', {
    path: source, pageNumber: 1, fieldId: plan[0].fieldId,
    sourceSha256: first.source_sha256, value: 'Single still works'
  })
  assert.equal(single.after, 'Single still works')
  assert.equal((await call('binder_status', {})).body, binderBefore,
    'form packet unexpectedly changed the open binder')
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private staged form copy was left behind')
  console.log('Public form batch MCP: cross-page atomic plan, guards, exact token, original/control preservation, and single-field compatibility OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
