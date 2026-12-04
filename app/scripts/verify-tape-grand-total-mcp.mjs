/** Public MCP acceptance for a read-only, ordered total of saved tapes. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-grand-total-'))
const source = path.join(root, 'labeled.pdf')
const access = isolatedAgentAccess(root, [root])
const require = createRequire(import.meta.url)
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
from pikepdf import NumberTree, Dictionary, String
import pikepdf, sys, os
path = sys.argv[1]
c = Canvas(path, pagesize=(612,792), invariant=1)
c.drawString(72,700,'Synthetic tape source 250.00')
c.save()
with pikepdf.open(path) as pdf:
    labels = NumberTree.new(pdf)
    pdf.Root.PageLabels = labels.obj
    labels[0] = Dictionary(P=String('A-1'))
    pdf.save(path + '.labeled')
os.replace(path + '.labeled', path)
`, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  client = new Client({ name: 'verify-tape-grand-total', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const tools = (await client.listTools()).tools.map((tool) => tool.name)
  assert(tools.includes('binder_tape_grand_total'))
  async function call(name, args = {}) {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, body: (reply.content ?? []).map((part) => part.text ?? '').join('\n') }
  }
  async function success(name, args = {}) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    return reply.body
  }
  async function denied(name, args, why) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.body}`)
  }
  await success('binder_new')
  await success('binder_add_pdfs', { paths: [source] })
  const status = await success('binder_status')
  const pageId = status.match(/\bpg_\d+\b/)?.[0]
  assert(pageId, status)
  await success('binder_add_tape', { pageId, nx: .2, ny: .2, title: 'Positive',
    entries: [{ value: 12.34, op: '+' }, { value: 2.34, op: '-' }] })
  await success('binder_add_tape', { pageId, nx: .75, ny: .2, title: 'Negative', entries: [-4.50] })
  const foot = await success('binder_foot', { pageId, label: 'Footing mismatch',
    amounts: ['600.00', '400.00'], expectedTotal: '750.00', nx: .45, ny: .65 })
  assert.match(foot, /DOES NOT FOOT/)
  const tapeId = (text) => text.match(/\b(tp_\d+)\b/)?.[1]
  const listed = await success('binder_annotations')
  const ids = [...listed.matchAll(/\b(tp_\d+)\b/g)].map((match) => match[1])
  assert.equal(new Set(ids).size, 3, listed)
  const positive = tapeId(listed.split('\n').find((line) => line.includes('Positive')) ?? '')
  const negative = tapeId(listed.split('\n').find((line) => line.includes('Negative')) ?? '')
  const footing = tapeId(foot)
  assert(positive && negative && footing)
  const outstanding = (await success('binder_review_queue')).match(/\bfx_\d+\b/)?.[0]
  assert(outstanding, 'expected a recorded open $250 footing discrepancy')
  const before = Object.fromEntries(await Promise.all(['binder_status', 'binder_annotations',
    'binder_history', 'binder_review_queue'].map(async (name) => [name, await success(name)])))

  await denied('binder_tape_grand_total', { tapeIds: [] }, 'empty selection')
  await denied('binder_tape_grand_total', { tapeIds: [positive, positive] }, 'duplicate ID')
  await denied('binder_tape_grand_total', { tapeIds: Array.from({ length: 101 }, (_, i) => `tp_${i + 1000}`) },
    'over 100 IDs')
  await denied('binder_tape_grand_total', { tapeIds: ['tp_missing'] }, 'missing ID')
  const result = JSON.parse(await success('binder_tape_grand_total', {
    tapeIds: [negative, footing, positive]
  }))
  assert.equal(result.cents, 100550)
  assert.equal(result.decimal, '1005.50')
  assert.deepEqual(result.rows.map((row) => row.tapeId), [negative, footing, positive])
  assert.deepEqual(result.rows.map((row) => row.cents), [-450, 100000, 1000])
  assert.deepEqual(result.rows.map((row) => row.decimal), ['-4.50', '1000.00', '10.00'])
  assert(result.rows.every((row) => row.pageId === pageId && row.pageNumber === 1 && row.pageLabel === 'A-1'))
  assert.deepEqual(result.rows.map((row) => row.currentDifferenceCents), [null, 25000, null])
  assert.deepEqual(result.rows.map((row) => row.openFindings.length), [0, 1, 0])
  assert.deepEqual(result.rows[1].openFindings.map((finding) => finding.id), [outstanding])
  assert.equal(result.rows[1].openFindings[0].pageId, pageId)
  assert.match(result.rows[1].openFindings[0].detail, /DOES NOT FOOT/)
  assert.deepEqual(result.rows.map((row) => row.title), ['Negative', 'Footing mismatch', 'Positive'])
  for (const [name, state] of Object.entries(before)) {
    assert.equal(await success(name), state, `grand total changed ${name}`)
  }
  await success('binder_remove_marks', { markIds: [negative] })
  const removedHistory = await success('binder_history')
  await denied('binder_tape_grand_total', { tapeIds: [negative, positive] }, 'stale removed tape ID')
  assert.equal(await success('binder_history'), removedHistory,
    'refused grand total changed the journal')
  if (process.platform !== 'win32') {
    const probed = spawnSync(PY, ['-m', 'workpaper_engine.cli'], {
      cwd: ENGINE, input: JSON.stringify({ cmd: 'probe', path: source }), encoding: 'utf8'
    })
    assert.equal(probed.status, 0, probed.stderr)
    const probe = JSON.parse(probed.stdout).probe
    const modelFile = path.join(root, 'session-model.cjs')
    const hostFile = path.join(root, 'live-host.cjs')
    await Promise.all([
      build({ entryPoints: [path.join(APP, 'src/renderer/src/session.ts')], bundle: true,
        platform: 'node', format: 'cjs', outfile: modelFile, logLevel: 'silent' }),
      build({ entryPoints: [path.join(APP, 'src/main/live-host.ts')], bundle: true,
        platform: 'node', format: 'cjs', outfile: hostFile, logLevel: 'silent' })
    ])
    const model = require(modelFile)
    const host = require(hostFile)
    let owned = model.addSource(model.newSession(), probe)
    const added = model.addTape(owned, { page: owned.pages[0].id, nx: .4, ny: .4,
      entries: [{ value: 5, op: '+' }], title: 'Live total' })
    owned = added.session
    let revision = 1, pushes = 0
    const previousEnv = Object.fromEntries(['HOME', 'USERPROFILE', 'APPDATA', 'XDG_CONFIG_HOME',
      'WPT_LIVE_ENDPOINT'].map((key) => [key, process.env[key]]))
    Object.assign(process.env, access.env, { WPT_LIVE_ENDPOINT: path.join(root, 'live-endpoint.json') })
    let liveClient
    try {
      const handle = await host.startLive({
        pull: async () => ({ session: structuredClone(owned), path: null,
          documentId: 'synthetic-live-total', revision }),
        push: async () => { pushes += 1; throw new Error('read-only grand total must not push') }
      })
      const env = { ...process.env, ...access.env, WPT_LIVE_ENDPOINT: handle.endpointFile }
      delete env.WPT_NO_LIVE
      liveClient = new Client({ name: 'verify-live-grand-total', version: '1.0.0' })
      await liveClient.connect(new StdioClientTransport({ command: process.execPath,
        args: [SERVER], env }))
      const query = async () => {
        const reply = await liveClient.callTool({ name: 'binder_tape_grand_total',
          arguments: { tapeIds: [added.id] } })
        const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
        assert(!reply.isError, body)
        return JSON.parse(body)
      }
      assert.equal((await query()).decimal, '5.00')
      owned = model.updateTape(owned, added.id, { entries: [{ value: 7, op: '+' }] })
      revision += 1
      assert.equal((await query()).decimal, '7.00', 'live query used a stale snapshot')
      assert.equal(pushes, 0, 'read-only live query pushed or journaled the binder')
    } finally {
      if (liveClient) await liveClient.close()
      await host.stopLive()
      for (const [key, value] of Object.entries(previousEnv)) {
        if (value === undefined) delete process.env[key]
        else process.env[key] = value
      }
    }
  }
  console.log('Public grand total MCP: signed cents, ordered tapes, current difference, saved open $250 finding and read-only refusal OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
}
