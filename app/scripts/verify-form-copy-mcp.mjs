/** Headless public MCP acceptance for one-field PDF form copies. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.join(APP, '..', 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
assert(existsSync(SERVER), 'run npm run build:mcp first')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-mcp-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'fillable.pdf')
const sourceCopy = path.join(root, 'replace-race.pdf')
const outsideSource = path.join(outside, 'hidden.pdf')
const protectedSource = path.join(root, 'password.pdf')
const edited = path.join(root, 'filled-copy.pdf')
const checked = path.join(root, 'checked-copy.pdf')
const gateEngine = path.join(root, 'delayed-engine.py')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')

function makePdf(file, secret = false) {
  const run = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.drawString(70, 740, 'Synthetic form fixture')
form = c.acroForm
form.textfield(name='client_name', tooltip='Client name', x=72, y=660,
    width=220, height=24, value=('SECRET-PASSWORD-DO-NOT-EXPOSE' if sys.argv[2] == '1' else 'Original'),
    fieldFlags=('password' if sys.argv[2] == '1' else ''), borderStyle='solid')
if sys.argv[2] != '1':
    form.checkbox(name='accepted', tooltip='Accepted', x=72, y=600,
        size=20, checked=False, buttonStyle='check')
c.showPage()
c.drawString(70, 740, 'No fields on this page')
c.save()
`, file, secret ? '1' : '0'], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(run.status, 0, run.stderr)
}

let client
try {
  makePdf(source)
  makePdf(outsideSource)
  makePdf(protectedSource, true)
  copyFileSync(source, sourceCopy)
  const original = readFileSync(source)
  if (process.platform !== 'win32') {
    writeFileSync(gateEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
value = command.get('value')
if command.get('cmd') == 'form_fill_apply' and value in ('Grant race', 'Source race'):
    key = 'grant' if value == 'Grant race' else 'source'
    gate = pathlib.Path(${JSON.stringify(root)})
    (gate / ('gate-' + key + '.ready')).write_text('ready')
    deadline = time.monotonic() + 15
    while not (gate / ('gate-' + key + '.go')).exists():
        if time.monotonic() > deadline: raise TimeoutError('form gate not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]],
    input=json.dumps(command), text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(gateEngine, 0o700)
  }
  const transport = new StdioClientTransport({
    command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: gateEngine }) }
  })
  client = new Client({ name: 'wpt-form-copy-check', version: '1.0.0' })
  await client.connect(transport)
  const available = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['form_fields', 'form_fill_preview', 'form_fill_apply']) {
    assert(available.includes(name), `missing public form tool ${name}`)
  }
  const call = async (name, args) => {
    const reply = await client.callTool({ name, arguments: args })
    const content = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/page_png|before_png|after_png|PNG_BASE64|SECRET-PASSWORD-DO-NOT-EXPOSE/.test(content),
      'private form image or protected value crossed MCP text')
    return { error: !!reply.isError, content }
  }
  const success = async (name, args) => {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.content}`)
    const parsed = JSON.parse(reply.content)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  const denied = async (name, args, why) => {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.content}`)
    return reply.content
  }
  const wait = async (file) => {
    for (let i = 0; i < 500 && !existsSync(file); i++) await new Promise((r) => setTimeout(r, 20))
    assert(existsSync(file), `engine did not reach ${file}`)
  }

  const status = (await call('binder_status', {})).content
  await denied('form_fields', { path: outsideSource, pageNumber: 1 }, 'outside source')
  await denied('form_fields', { path: source, pageNumber: 0 }, 'page zero')
  const protectedReply = await denied('form_fields', { path: protectedSource, pageNumber: 1 }, 'password field')
  assert.match(protectedReply, /FORM_PROTECTED_FIELD/)
  assert(!protectedReply.includes(protectedSource) && !protectedReply.includes('trace'),
    'protected-field refusal exposed a path or engine traceback')
  const listed = await success('form_fields', { path: source, pageNumber: 1 })
  assert.equal(listed.source_sha256, sha(source))
  assert.equal(listed.pageNumber, 1)
  assert.equal(listed.field_count, 2)
  assert.equal(listed.fields.length, 2)
  assert(!('provenance' in listed) && !('page_png' in listed))
  assert(listed.fields.every((field) => field.rect.every((v) => Number.isFinite(v))))
  const textField = listed.fields.find((field) => field.kind === 'text')
  const checkField = listed.fields.find((field) => field.kind === 'checkbox')
  assert(textField && checkField)
  assert.equal(textField.value, 'Original')
  assert.equal(checkField.value, false)
  const blankPage = await success('form_fields', { path: source, pageNumber: 2 })
  assert.equal(blankPage.field_count, 0)
  await denied('form_fields', { path: source, pageNumber: 3 }, 'out-of-range page')
  await denied('form_fields', { path: source, pageNumber: 1,
    expectedSha256: '0'.repeat(64) }, 'stale PDF SHA')

  const choice = { path: source, pageNumber: 1, fieldId: textField.id,
    sourceSha256: listed.source_sha256, value: 'Changed' }
  await denied('form_fill_preview', { ...choice, path: outsideSource }, 'outside preview source')
  await denied('form_fill_preview', { ...choice, sourceSha256: '0'.repeat(64) }, 'stale PDF SHA')
  await denied('form_fill_preview', { ...choice, fieldId: 'missing' }, 'unknown field')
  await denied('form_fill_preview', { ...choice, value: true }, 'wrong field value type')
  const preview = await success('form_fill_preview', choice)
  assert.equal(preview.before, 'Original')
  assert.equal(preview.after, 'Changed')
  assert.equal(preview.field_id, textField.id)
  assert.deepEqual(preview.rect, textField.rect)
  assert(preview.preview_id)
  const request = { ...choice, previewId: preview.preview_id, output: edited }
  await denied('form_fill_apply', { ...request, path: outsideSource }, 'outside apply source')
  await denied('form_fill_apply', { ...request, previewId: 'bad' }, 'wrong preview token')
  await denied('form_fill_apply', { ...request, output: source }, 'same source output')
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'existing')
  await denied('form_fill_apply', { ...request, output: collision }, 'existing output')
  assert.equal(readFileSync(collision, 'utf8'), 'existing')
  await denied('form_fill_apply', { ...request, output: path.join(outside, 'denied.pdf') }, 'outside output')
  const applied = await success('form_fill_apply', request)
  assert.equal(applied.output_sha256, sha(edited))
  assert.equal(applied.output_path, realpathSync(edited))
  assert(readFileSync(source).equals(original), 'source PDF changed during form fill')
  const reread = await success('form_fields', { path: edited, pageNumber: 1 })
  assert.equal(reread.fields.find((field) => field.kind === 'text')?.value, 'Changed')
  await denied('form_fill_apply', request, 'reused destination')

  const checkChoice = { path: source, pageNumber: 1, fieldId: checkField.id,
    sourceSha256: listed.source_sha256, value: true }
  const checkPreview = await success('form_fill_preview', checkChoice)
  assert.equal(checkPreview.before, false)
  const checkApplied = await success('form_fill_apply', {
    ...checkChoice, previewId: checkPreview.preview_id, output: checked })
  assert.equal(checkApplied.after, true)
  assert.equal((await success('form_fields', { path: checked, pageNumber: 1 })).fields
    .find((field) => field.kind === 'checkbox')?.value, true)

  const stale = path.join(root, 'stale.pdf')
  copyFileSync(source, stale)
  const staleFields = await success('form_fields', { path: stale, pageNumber: 1 })
  const staleChoice = { path: stale, pageNumber: 1,
    fieldId: staleFields.fields.find((field) => field.kind === 'text').id,
    sourceSha256: staleFields.source_sha256, value: 'Stale' }
  const stalePreview = await success('form_fill_preview', staleChoice)
  writeFileSync(stale, Buffer.concat([readFileSync(stale), Buffer.from('\n% changed\n')]))
  await denied('form_fill_apply', { ...staleChoice, previewId: stalePreview.preview_id,
    output: path.join(root, 'stale-output.pdf') }, 'changed source')
  assert(!existsSync(path.join(root, 'stale-output.pdf')))

  if (process.platform !== 'win32') {
    const grantChoice = { ...choice, value: 'Grant race' }
    const grantPreview = await success('form_fill_preview', grantChoice)
    const grantOutput = path.join(root, 'grant-race.pdf')
    const pending = call('form_fill_apply', { ...grantChoice,
      previewId: grantPreview.preview_id, output: grantOutput })
    await wait(path.join(root, 'gate-grant.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-grant.go'), 'go')
    const revoked = await pending
    assert(revoked.error, `revoked grant published output: ${revoked.content}`)
    assert(!existsSync(grantOutput))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))

    const replacementFields = await success('form_fields', { path: sourceCopy, pageNumber: 1 })
    const replaceChoice = { path: sourceCopy, pageNumber: 1,
      fieldId: replacementFields.fields.find((field) => field.kind === 'text').id,
      sourceSha256: replacementFields.source_sha256, value: 'Source race' }
    const replacePreview = await success('form_fill_preview', replaceChoice)
    const replaceOutput = path.join(root, 'source-race.pdf')
    const replacing = call('form_fill_apply', { ...replaceChoice,
      previewId: replacePreview.preview_id, output: replaceOutput })
    await wait(path.join(root, 'gate-source.ready'))
    const alternate = path.join(root, 'alternate.pdf')
    makePdf(alternate)
    renameSync(alternate, sourceCopy) // fresh inode, same visible filename
    writeFileSync(path.join(root, 'gate-source.go'), 'go')
    const replaced = await replacing
    assert(replaced.error, `replaced source published output: ${replaced.content}`)
    assert(!existsSync(replaceOutput))
  }
  assert.equal((await call('binder_status', {})).content, status,
    'file-scoped form operations changed the active binder')
  assert(!readdirSync(root).some((name) => name.startsWith('.ledgerpdf-edit-copy-')),
    'private staged PDF remains')
  console.log('PASS MCP form copy: text/checkbox, protected refusal, scopes, hashes, exclusive output, revoke and replace races')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(outside, { recursive: true, force: true })
}
