/** Public stdio MCP acceptance for the binder-wide calculator register. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, REPO, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(os.tmpdir(), 'wpt-calculator-memory-'))
const source = path.join(dir, 'native-source.pdf')
const working1 = path.join(dir, 'working-one.pdf')
const working2 = path.join(dir, 'working-two.pdf')
const clearedWorking = path.join(dir, 'working-cleared.pdf')
const recipient = path.join(dir, 'recipient-flattened.pdf')
const py = spawnSync(buildPython(), ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
doc = Canvas(sys.argv[1], pagesize=(612, 792))
doc.drawString(72, 700, 'Synthetic source amount 250.00')
doc.showPage()
doc.save()
`, source], { cwd: APP, encoding: 'utf8', timeout: 30_000 })
assert.equal(py.status, 0, py.stderr)
const sourceHash = createHash('sha256').update(readFileSync(source)).digest('hex')
const access = isolatedAgentAccess(dir, [dir])
const transport = new StdioClientTransport({
  command: process.execPath,
  args: [path.join(APP, 'out', 'mcp-server.cjs')],
  env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
})
const client = new Client({ name: 'calculator-memory-acceptance', version: '1' })
let passed = false

function engine(command) {
  const run = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: path.join(REPO, 'engine'), input: JSON.stringify(command), encoding: 'utf8', timeout: 30_000
  })
  assert.equal(run.status, 0, `${run.stderr}\n${run.stdout}`)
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
`, file], { cwd: path.join(REPO, 'engine'), encoding: 'utf8', timeout: 30_000 })
  assert.equal(read.status, 0, `${read.stderr}\n${read.stdout}`)
  return JSON.parse(read.stdout)
}

try {
  await client.connect(transport)
  async function raw(name, args = {}) {
    const result = await client.callTool({ name, arguments: args })
    return { isError: !!result.isError, body: (result.content ?? []).map((part) => part.text ?? '').join('\n') }
  }
  async function call(name, args = {}, error = false) {
    const result = await raw(name, args)
    assert.equal(result.isError, error, `${name}: ${result.body}`)
    return result.body
  }
  async function memory(expected) {
    const result = JSON.parse(await call('binder_calculator_memory', { action: 'read' }))
    assert.deepEqual(result, expected)
    return result
  }
  async function historyCount() {
    const body = await call('binder_history')
    const count = Number(body.match(/^(\d+) recorded change\(s\)/)?.[1])
    assert.ok(Number.isSafeInteger(count), body)
    return count
  }

  await call('binder_new')
  await memory({ cents: null, decimal: null })
  await call('binder_add_pdfs', { paths: [source] })
  const pageId = (await call('binder_status')).match(/\bpg_\d+\b/)?.[0]
  assert.ok(pageId)
  await memory({ cents: null, decimal: null })

  const changed = async (args, expected) => {
    const result = JSON.parse(await call('binder_calculator_memory', args))
    assert.deepEqual(result, expected)
  }
  await changed({ action: 'add', expected: null, amount: '0.00' }, { cents: 0, decimal: '0.00' })
  await changed({ action: 'add', expected: '0.00', amount: '0.10' }, { cents: 10, decimal: '0.10' })
  await changed({ action: 'add', expected: '0.10', amount: '0.20' }, { cents: 30, decimal: '0.30' })

  const beforeInvalid = await historyCount()
  await call('binder_calculator_memory', { action: 'add', amount: '1.00' }, true)
  await call('binder_calculator_memory', { action: 'add', expected: null, amount: '1.00' }, true)
  await call('binder_calculator_memory', { action: 'add', expected: '0.30', amount: '1.005' }, true)
  await call('binder_calculator_memory', { action: 'subtract', expected: '0.30', tapeId: 'tp_missing' }, true)
  await call('binder_calculator_memory', { action: 'add', expected: '0.30', amount: '1.00', tapeId: 'tp_missing' }, true)
  await call('binder_calculator_memory', { action: 'read', amount: '1.00' }, true)
  assert.equal(await historyCount(), beforeInvalid, 'invalid and stale calls do not journal')
  await memory({ cents: 30, decimal: '0.30' })

  const beforeRace = await historyCount()
  const contenders = await Promise.all([
    raw('binder_calculator_memory', { action: 'add', expected: '0.30', amount: '0.01' }),
    raw('binder_calculator_memory', { action: 'add', expected: '0.30', amount: '0.01' })
  ])
  assert.deepEqual(contenders.map((item) => item.isError).sort(), [false, true],
    'the same expected value must authorize exactly one concurrent mutation')
  await memory({ cents: 31, decimal: '0.31' })
  assert.equal(await historyCount(), beforeRace + 1, 'exactly one race winner journaled')

  const footed = await call('binder_foot', {
    pageId, label: 'Synthetic $250 source', amounts: ['100.00', '150.00'],
    expectedTotal: '250.00', nx: 0.5, ny: 0.55
  })
  assert.match(footed, /FOOTS/)
  const tapeId = footed.match(/Tape (tp_\d+)/)?.[1]
  assert.ok(tapeId)
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId })).total, '250.00')

  await call('binder_save', { path: working1 })
  assert.equal(engine({ cmd: 'open_binder', path: working1 }).binder.session.calculatorMemoryCents, 31)
  assert.equal(publishedSession(working1).formatVersion, 10,
    'the public MCP save must publish the memory register in a v10 working-file envelope')
  await call('binder_new')
  await memory({ cents: null, decimal: null })
  if (process.env.WPT_VERIFY_OLDER_MCP) {
    const old = new Client({ name: 'pre-memory-reader-check', version: '1' })
    const originalBytes = readFileSync(working1)
    try {
      await old.connect(new StdioClientTransport({ command: process.execPath,
        args: [process.env.WPT_VERIFY_OLDER_MCP],
        env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
      const response = await old.callTool({ name: 'binder_open', arguments: { path: working1 } })
      assert(response.isError && response.content.some((part) => /newer version.*format 10/i.test(part.text)),
        'a pre-memory v9 reader must refuse editable open')
      assert.deepEqual(readFileSync(working1), originalBytes)
    } finally {
      await old.close()
    }
  }
  await call('binder_open', { path: working1 })
  await memory({ cents: 31, decimal: '0.31' })
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId })).total, '250.00',
    'saved footed tape remains the source for M−')
  await changed({ action: 'subtract', expected: '0.31', tapeId }, { cents: -24969, decimal: '-249.69' })
  await call('binder_save', { path: working2 })
  const embedded = engine({ cmd: 'open_binder', path: working2 }).binder.session
  assert.equal(embedded.calculatorMemoryCents, -24969)
  assert.equal(publishedSession(working2).formatVersion, 10)
  assert.deepEqual(embedded.tapes.find((item) => item.id === tapeId).entries.map((item) => item.value), [100, 150])
  await call('binder_export', { output: recipient, flatten: true })
  assert.ok(!engine({ cmd: 'open_binder', path: recipient }).binder.session,
    'flattened recipient contains no editable session or memory')
  assert.ok(!readFileSync(recipient).includes(Buffer.from('calculatorMemoryCents')),
    'recipient PDF contains no memory field name')

  await call('binder_new')
  await memory({ cents: null, decimal: null })
  await call('binder_open', { path: working2 })
  await memory({ cents: -24969, decimal: '-249.69' })
  await changed({ action: 'clear', expected: '-249.69' }, { cents: null, decimal: null })
  await call('binder_save', { path: clearedWorking })
  const clearedEnvelope = publishedSession(clearedWorking)
  assert.equal(clearedEnvelope.formatVersion, 8, 'cleared text binder returns to the v8 envelope')
  assert.ok(!Object.hasOwn(clearedEnvelope, 'calculatorMemoryCents'))
  await changed({ action: 'add', expected: null, amount: '90071992547409.91' },
    { cents: Number.MAX_SAFE_INTEGER, decimal: '90071992547409.91' })
  await memory({ cents: Number.MAX_SAFE_INTEGER, decimal: '90071992547409.91' })
  assert.equal(createHash('sha256').update(readFileSync(source)).digest('hex'), sourceHash,
    'the original native source PDF was not changed')
  passed = true
} finally {
  await transport.close()
  if (passed) rmSync(dir, { recursive: true, force: true })
}
console.log('calculator memory public MCP and PDF persistence: passed')
