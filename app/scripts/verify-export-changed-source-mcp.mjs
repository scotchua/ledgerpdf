/** Public stdio MCP checks for binder_export source guards and accessibility tagging. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-export-changed-source-'))
const sourceName = 'changed-source-fixture.pdf'
const source = path.join(root, sourceName)
const access = isolatedAgentAccess(root, [root])
let client

function writeSource(text) {
  const run = spawnSync(PY, ['-c', `
import sys
from reportlab.pdfgen.canvas import Canvas
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
c.setFont('Helvetica',15)
c.drawString(72,700,sys.argv[2])
c.showPage()
c.save()
`, source, text], { cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE } })
  assert.equal(run.status, 0, run.stderr || run.stdout)
}

async function call(name, args = {}) {
  const reply = await client.callTool({ name, arguments: args })
  return { error: !!reply.isError,
    body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
}

async function ok(name, args = {}) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}

async function checkAccessibleExport() {
  const embedded = path.join(root, 'embedded.pdf')
  const tagged = path.join(root, 'tagged.pdf')
  const ordinary = path.join(root, 'ordinary.pdf')
  const refused = path.join(root, 'refused.pdf')
  const font = path.resolve(ENGINE, '../tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf')
  const fixture = spawnSync(PY, ['-c', `
import sys
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
pdfmetrics.registerFont(TTFont('EmbeddedFixture', sys.argv[2]))
c = Canvas(sys.argv[1], pagesize=(612, 792), initialFontName='EmbeddedFixture')
c.drawString(72, 700, 'Synthetic source with an embedded font.')
c.save()
`, embedded, font], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(fixture.status, 0, fixture.stderr || fixture.stdout)
  const embeddedBytes = readFileSync(embedded)
  const unsupportedBytes = readFileSync(source)

  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [embedded] })
  for (const flatten of [undefined, false]) {
    const args = { output: refused, accessible: true, ...(flatten === undefined ? {} : { flatten }) }
    const rejection = await call('binder_export', args)
    assert(rejection.error, rejection.body)
    assert.match(rejection.body, /require flatten: true/i)
    assert(!existsSync(refused))
  }
  const wrongType = await call('binder_export', { output: refused, flatten: true, accessible: 'true' })
  assert(wrongType.error, 'accessible must be a boolean')
  assert(!existsSync(refused))

  const body = await ok('binder_export', { output: tagged, flatten: true, accessible: true })
  assert.match(body, /structure tags written/i)
  assert.match(body, /conformance is pending independent veraPDF validation/i)
  const taggedBytes = readFileSync(tagged)
  const ordinaryBody = await ok('binder_export', { output: ordinary, flatten: true, accessible: false })
  assert.doesNotMatch(ordinaryBody, /structure tags written|PDF\/UA/i)
  const readback = spawnSync(PY, ['-c', `
import sys
import pikepdf
with pikepdf.open(sys.argv[1]) as source, pikepdf.open(sys.argv[2]) as ordinary:
    for pdf in (source, ordinary):
        assert '/StructTreeRoot' not in pdf.Root
with pikepdf.open(sys.argv[3]) as tagged:
    assert len(tagged.pages) == 1
    assert tagged.Root.MarkInfo.Marked is True
    assert '/ParentTree' in tagged.Root.StructTreeRoot
    assert '/StructParents' in tagged.pages[0].obj
    assert tagged.Root.WPT_Flattened is True
`, embedded, ordinary, tagged], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(readback.status, 0, readback.stderr || readback.stdout)

  // A Standard-14-only fixture cannot receive tags from this engine. Exercise
  // both a new output and a digest-matched prior export this binder can replace.
  await ok('binder_add_pdfs', { paths: [source] })
  const history = await ok('binder_history')
  for (const output of [refused, tagged]) {
    const rejection = await call('binder_export', { output, flatten: true, accessible: true })
    assert(rejection.error, rejection.body)
    assert.match(rejection.body, /fonts? .*not embedded/i)
  }
  assert(!existsSync(refused))
  assert(readFileSync(tagged).equals(taggedBytes), 'failed tagged export replaced its prior output')
  assert(readFileSync(embedded).equals(embeddedBytes))
  assert(readFileSync(source).equals(unsupportedBytes))
  assert.equal(await ok('binder_history'), history)
  console.log('PASS public binder_export accessibility: tags read back, invalid options refused, unsupported export atomic')
}

try {
  writeSource('Original control figure 250.00')
  assert(existsSync(SERVER), 'Build MCP before running this check')
  client = new Client({ name: 'export-changed-source-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const tools = (await client.listTools()).tools.map(item => item.name)
  assert(tools.includes('binder_export'))
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  const prior = path.join(root, 'prior-export.pdf')
  await ok('binder_export', { output: prior, flatten: true })
  const priorBytes = readFileSync(prior)

  writeSource('Modified control figure 999.00')

  const names = ['binder_status', 'binder_history', 'binder_bookmarks', 'binder_review_queue']
  const before = Object.fromEntries(await Promise.all(names.map(async n => [n, await ok(n)])))
  const fresh = path.join(root, 'fresh-export.pdf')
  for (const [output, label] of [[prior, 'prior destination'], [fresh, 'fresh destination']]) {
    const refusal = await call('binder_export', { output, flatten: true })
    assert(refusal.error, `changed source was exported to the ${label}: ${refusal.body}`)
    assert.match(refusal.body, /a source file changed after it was imported/i)
    assert.doesNotMatch(refusal.body, /source PDF/i)
    assert.match(refusal.body, /restore the originally imported file/i)
    assert.match(refusal.body, /reload and review the changed file/i)
    assert.doesNotMatch(refusal.body, /[0-9a-f]{64}|expected|got |ValueError|source changed (since|during)/i)
    for (const leak of [root, sourceName, 'prior-export', 'fresh-export', os.tmpdir()]) {
      assert(!refusal.body.includes(leak), `refusal leaked ${leak}`)
    }
  }
  assert(readFileSync(prior).equals(priorBytes), 'prior export was altered by a refused export')
  assert(!existsSync(fresh), 'refused export created a fresh destination')
  for (const n of names) assert.equal(await ok(n), before[n], `refused export changed ${n}`)
  console.log('PASS public binder_export changed-source refusal: fixed text, no path or digest, prior export preserved, fresh destination absent, history unchanged')
  await checkAccessibleExport()
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
