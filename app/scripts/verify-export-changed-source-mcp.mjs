/** Public stdio MCP check: binder_export refuses a changed source with fixed, non-leaking text. */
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
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
