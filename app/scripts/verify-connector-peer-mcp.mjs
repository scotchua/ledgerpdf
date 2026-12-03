/** Public MCP acceptance for exact connector peers and legacy page-only refs. */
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-connector-peer-'))
const source = path.join(root, 'labeled.pdf')
const access = isolatedAgentAccess(root, [root])
const require = createRequire(import.meta.url)
let client
try {
  const made = spawnSync(PY, ['-c', [
    'from reportlab.pdfgen.canvas import Canvas',
    'from pikepdf import NumberTree, Dictionary, String',
    'import pikepdf, sys, os',
    'path = sys.argv[1]',
    'c = Canvas(path, pagesize=(612,792), invariant=1)',
    'for i in range(3):',
    "    c.drawString(72,700,f'Synthetic connector page {i+1}: $250.00')",
    '    c.showPage()',
    'c.save()',
    'with pikepdf.open(path) as pdf:',
    '    labels = NumberTree.new(pdf)',
    '    pdf.Root.PageLabels = labels.obj',
    "    for i, label in enumerate(['同','同','C']): labels[i] = Dictionary(P=String(label))",
    "    pdf.save(path+'.labeled')",
    "os.replace(path+'.labeled',path)"
  ].join('\n'), source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  client = new Client({ name: 'verify-connector-peer', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  assert((await client.listTools()).tools.some(tool => tool.name === 'binder_connector_peer'))
  async function call(using, name, args = {}) {
    const reply = await using.callTool({ name, arguments: args })
    return { error: !!reply.isError,
      body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
  }
  async function success(using, name, args = {}) {
    const reply = await call(using, name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    return reply.body
  }
  async function denied(using, name, args, why) {
    const reply = await call(using, name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.body}`)
  }
  const query = async (using, markId) => JSON.parse(await success(using,
    'binder_connector_peer', { markId }))
  await success(client, 'binder_new')
  await success(client, 'binder_add_pdfs', { paths: [source] })
  const status = await success(client, 'binder_status')
  const pages = [...status.matchAll(/\bpg_\d+\b/g)].map(match => match[0])
  assert.equal(pages.length, 3, status)
  const foot = await success(client, 'binder_foot', { pageId: pages[0],
    label: 'Unrelated open $250', amounts: ['600.00', '400.00'],
    expectedTotal: '750.00', nx: .4, ny: .6 })
  assert.match(foot, /DOES NOT FOOT/)
  await success(client, 'binder_place_connector', { pageId: pages[0], nx: .2, ny: .3,
    label: '1' })
  await success(client, 'binder_place_connector', { pageId: pages[1], nx: .8, ny: .7,
    label: '1' })
  const inventory = JSON.parse(await success(client, 'binder_mark_inventory',
    { token: 'connector', limit: 100 }))
  const pairedMarks = inventory.marks.filter(mark => mark.kind === 'conn')
  assert.equal(pairedMarks.length, 2)
  const [first, second] = pairedMarks
  const before = Object.fromEntries(await Promise.all([
    'binder_status', 'binder_history', 'binder_review_queue', 'binder_current_page'
  ].map(async name => [name, await success(client, name)])))
  const found = await query(client, first.id)
  assert.equal(found.status, 'paired')
  assert.deepEqual(found.source, { markId: first.id, pageId: pages[0],
    pageNumber: 1, pageLabel: '同', nx: .2, ny: .3 })
  assert.deepEqual(found.peer, { markId: second.id, pageId: pages[1],
    pageNumber: 2, pageLabel: '同', nx: .8, ny: .7 })
  const reverse = await query(client, second.id)
  assert.equal(reverse.status, 'paired')
  assert.deepEqual(reverse.peer, found.source)
  await denied(client, 'binder_connector_peer', { markId: 'mk_absent' }, 'absent ID')
  for (const [name, snapshot] of Object.entries(before)) {
    assert.equal(await success(client, name), snapshot,
      `read-only peer lookup changed ${name}`)
  }
  await success(client, 'binder_move_pages', { pageIds: [pages[1]], beforeIndex: 0 })
  const moved = await query(client, first.id)
  assert.equal(moved.source.pageNumber, 2)
  assert.equal(moved.peer.pageNumber, 1)
  assert.equal(moved.peer.pageId, pages[1])
  assert.equal(moved.peer.pageLabel, '同')
  await success(client, 'binder_place_connector', { pageId: pages[2], nx: .15,
    ny: .15, label: '2' })
  await success(client, 'binder_place_connector', { pageId: pages[2], nx: .85,
    ny: .85, label: '2' })
  const sameMarks = JSON.parse(await success(client, 'binder_mark_inventory',
    { token: 'connector', limit: 100 })).marks.filter(mark => mark.pageId === pages[2])
  assert.equal(sameMarks.length, 2)
  const same = await query(client, sameMarks[0].id)
  assert.equal(same.status, 'paired')
  assert.equal(same.source.pageId, same.peer.pageId)
  assert.notEqual(same.source.markId, same.peer.markId)
  assert.equal(same.peer.nx, sameMarks[1].nx)
  await success(client, 'binder_remove_marks', { markIds: [second.id] })
  const orphan = await query(client, first.id)
  assert.equal(orphan.status, 'unavailable')
  assert(!('peer' in orphan) && !('targetPage' in orphan),
    'orphaned pair fabricated a destination')

  // Live owner snapshots exercise states that normal placement rightly refuses:
  // a third mark, legacy page-only data, and a broken reciprocal link.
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
    const [p0, p1, p2] = owned.pages.map(page => page.id)
    const a = model.placeConnector(owned, { page: p0, nx: .1, ny: .2, size: 24, label: 'A' })
    const b = model.placeConnector(a.session, { page: p1, nx: .8, ny: .9, size: 24, label: 'A' })
    const third = model.addMark(b.session, { page: p2, kind: 'conn', nx: .5,
      ny: .5, size: 24, text: 'A' })
    const legacy = model.addMark(third.session, { page: p0, kind: 'conn', nx: .4,
      ny: .4, size: 24, text: 'B', refTarget: p2 })
    owned = legacy.session
    let revision = 1, pushes = 0
    const oldEnv = Object.fromEntries(['HOME', 'USERPROFILE', 'APPDATA',
      'XDG_CONFIG_HOME', 'WPT_LIVE_ENDPOINT'].map(key => [key, process.env[key]]))
    Object.assign(process.env, access.env, { WPT_LIVE_ENDPOINT: path.join(root, 'live-endpoint.json') })
    let liveClient
    try {
      const handle = await host.startLive({
        pull: async () => ({ session: structuredClone(owned), path: null,
          currentPage: p1, documentId: 'synthetic-connector-peer', revision }),
        push: async () => { pushes += 1; throw new Error('read-only connector lookup pushed') }
      })
      const env = { ...process.env, ...access.env, WPT_LIVE_ENDPOINT: handle.endpointFile }
      delete env.WPT_NO_LIVE
      liveClient = new Client({ name: 'verify-live-connector-peer', version: '1.0.0' })
      await liveClient.connect(new StdioClientTransport({ command: process.execPath,
        args: [SERVER], env }))
      const liveBefore = JSON.stringify(owned)
      const openPage = await success(liveClient, 'binder_current_page')
      const pairWithThird = await query(liveClient, a.id)
      assert.equal(pairWithThird.status, 'paired')
      assert.equal(pairWithThird.peer.markId, b.id)
      assert.equal((await query(liveClient, third.id)).status, 'unavailable')
      const pageOnly = await query(liveClient, legacy.id)
      assert.equal(pageOnly.status, 'page-only')
      assert.deepEqual(pageOnly.targetPage, { pageId: p2, pageNumber: 3, pageLabel: 'C' })
      assert(!('nx' in pageOnly.targetPage) && !('ny' in pageOnly.targetPage) &&
        !('peer' in pageOnly), 'legacy page-only result invented a figure')
      assert.equal(await success(liveClient, 'binder_current_page'), openPage)
      assert.equal(JSON.stringify(owned), liveBefore)
      assert.equal(pushes, 0)
      owned = { ...owned, marks: owned.marks.map(mark => mark.id === a.id
        ? { ...mark, refTarget: p2 } : mark) }
      revision += 1
      const wrongPrintedPage = await query(liveClient, a.id)
      assert.equal(wrongPrintedPage.status, 'unavailable')
      assert(!('peer' in wrongPrintedPage) && !('targetPage' in wrongPrintedPage),
        'stale printed page reference fabricated a figure')
      owned = JSON.parse(liveBefore)
      revision += 1
      owned = { ...owned, links: owned.links.filter(link =>
        !(link.connectorFromMarkId === a.id && link.connectorToMarkId === b.id)) }
      revision += 1
      const stale = await query(liveClient, a.id)
      assert.equal(stale.status, 'unavailable')
      assert(!('peer' in stale) && !('targetPage' in stale))
      owned = { ...owned, marks: owned.marks.map(mark => mark.id === legacy.id
        ? { ...mark, refTarget: 'pg_missing' } : mark) }
      revision += 1
      assert.equal((await query(liveClient, legacy.id)).status, 'unavailable')
      assert.equal(pushes, 0)
    } finally {
      if (liveClient) await liveClient.close()
      await host.stopLive()
      for (const [key, value] of Object.entries(oldEnv)) {
        if (value === undefined) delete process.env[key]
        else process.env[key] = value
      }
    }
  }
  console.log('Public connector-peer MCP: exact reciprocal mark, current page/label, legacy page-only, same-page, third/orphan/stale and read-only live state OK')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
}
