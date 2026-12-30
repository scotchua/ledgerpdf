/**
 * An agent reading a page a person edited in the open document. Synthetic data only.
 *
 * LedgerPDF keeps edited pages in its own folder, which nobody approves. The
 * agent may read one only while the app says it belongs to the open document
 * and the file it was made from is in an approved folder.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'wpt-open-edits-mcp-')))
const require = createRequire(import.meta.url)
const [approved, other, own] = ['approved', 'other', 'own'].map((name) => path.join(root, name))
for (const dir of [approved, other, own]) mkdirSync(dir)
const profile = isolatedAgentAccess(root, [approved])
const python = (args, input) => spawnSync(buildPython(), args,
  { cwd: path.resolve(APP, '..', 'engine'), input, encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } })
const original = path.join(approved, 'Rent.pdf')
const elsewhere = path.join(other, 'Rent.pdf')
const edited = path.join(own, '.Rent.01234567-89ab-4cde-8f01-23456789abcd.wpt-working.pdf')
let client
try {
  for (const [file, words] of [[original, 'Before'], [elsewhere, 'Before'], [edited, 'Edited page words']]) {
    const made = python(['-c', `import sys
from reportlab.pdfgen import canvas
c = canvas.Canvas(sys.argv[1]); c.drawString(72, 700, sys.argv[2]); c.save()`, file, words])
    assert.equal(made.status, 0, made.stderr)
  }
  const probed = JSON.parse(python(['-m', 'workpaper_engine.cli'], JSON.stringify({ cmd: 'probe', path: edited })).stdout)
  const [model, host] = await Promise.all([['session', 'src/renderer/src/session.ts'], ['host', 'src/main/live-host.ts']]
    .map(async ([name, entry]) => {
      const outfile = path.join(root, `${name}.cjs`)
      await build({ entryPoints: [path.join(APP, entry)], bundle: true, platform: 'node', format: 'cjs', outfile, logLevel: 'silent' })
      return require(outfile)
    }))
  const session = model.addSource(model.newSession(), probed.probe)
  let openEdits
  const before = { ...process.env }
  Object.assign(process.env, profile.env, { WPT_LIVE_ENDPOINT: path.join(root, 'live-endpoint.json') })
  const handle = await host.startLive({
    pull: async () => ({ session: structuredClone(session), path: null, documentId: 'open', revision: 1, openEdits }),
    push: async () => {}
  })
  const env = { ...process.env, WPT_LIVE_ENDPOINT: handle.endpointFile, WPT_ENGINE_PYTHON: buildPython() }
  delete env.WPT_NO_LIVE
  client = new Client({ name: 'open-edits', version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  const read = async () => {
    const reply = await client.callTool({ name: 'binder_read_page', arguments: { pageId: session.pages[0].id } })
    return { refused: !!reply.isError, text: reply.content.map((part) => part.text ?? '').join('\n') }
  }
  openEdits = [{ path: edited, origin: original }]
  const allowed = await read()
  assert.ok(!allowed.refused && allowed.text.includes('Edited page words'), allowed.text)
  for (const [claim, why] of [
    [[{ path: edited, origin: elsewhere }], 'made from a file outside the approved folders'],
    [[{ path: edited, origin: path.join(approved, 'Gone.pdf') }], 'made from a file that is not there'],
    [[], 'not part of the open document'], [undefined, 'an app that says nothing about it']
  ]) {
    openEdits = claim
    const refused = await read()
    assert.ok(refused.refused && /outside the approved folders/.test(refused.text), `${why}: ${refused.text}`)
    assert.ok(!refused.text.includes('Edited page words'))
  }
  await client.close()
  client = undefined
  await host.stopLive()
  Object.assign(process.env, before)
  console.log('verify-open-edits-mcp: PASS')
} finally {
  await client?.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
}
