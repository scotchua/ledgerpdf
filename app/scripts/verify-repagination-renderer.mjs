/** Hidden Electron integration: real RepaginationPanel Apply, one-step undo, redo. */
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.dirname(APP)
const OUT_ROOT = path.join(REPO, 'spike', 'out')
mkdirSync(OUT_ROOT, { recursive: true })
const out = mkdtempSync(path.join(OUT_ROOT, 'repagination-renderer-'))
const binder = path.join(out, 'editable.pdf')
const access = isolatedAgentAccess(path.join(out, 'agent-profile'), [path.join(REPO, 'spike')])
const transport = new StdioClientTransport({
  command: process.execPath, args: [path.join(APP, 'out', 'mcp-server.cjs')],
  env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
})
const client = new Client({ name: 'repagination-renderer-fixture', version: '1.0.0' })

function pageIds(status) {
  return [...status.matchAll(/\bpg_\d+\b/g)].map((match) => match[0])
}

try {
  await client.connect(transport)
  const call = async (name, args = {}) => {
    const result = await client.callTool({ name, arguments: args })
    const output = (result.content ?? []).map((part) => part.text ?? '').join('\n')
    if (result.isError) throw new Error(`${name}: ${output}`)
    return output
  }
  await call('binder_new')
  await call('binder_add_pdfs', { paths: [
    path.join(REPO, 'spike', 'fixtures', 'fixture_a.pdf'),
    path.join(REPO, 'spike', 'fixtures', 'fixture_b.pdf')
  ] })
  const ids = pageIds(await call('binder_status'))
  if (ids.length !== 6) throw new Error(`Expected six fixture pages, got ${ids.length}`)
  await call('binder_place_mark', { pageId: ids[0], kind: 'tick', nx: 0.7, ny: 0.7 })
  await call('binder_place_connector', { pageId: ids[1], nx: 0.5, ny: 0.5, label: 'A' })
  await call('binder_place_connector', { pageId: ids[5], nx: 0.5, ny: 0.5, label: 'A' })
  await call('binder_save', { path: binder })
  const bookmarks = await call('binder_bookmarks')
  if (!bookmarks.includes('fixture_a') || !bookmarks.includes('fixture_b')) {
    throw new Error(`Missing source bookmark sections: ${bookmarks}`)
  }
} finally {
  await transport.close()
}

const check = spawnSync('python3', [path.join(APP, 'scripts', 'verify-repagination-renderer.py'), binder], {
  cwd: APP, encoding: 'utf8', timeout: 150_000,
  env: { ...process.env, PYTHONPATH: path.join(APP, 'scripts') }
})
if (check.stdout) process.stdout.write(check.stdout)
if (check.stderr) process.stderr.write(check.stderr)
if (check.error || check.status !== 0) {
  throw new Error(`Hidden renderer check failed (${check.status ?? check.error}); evidence: ${out}`)
}
console.log(`PASS hidden renderer Apply/Undo/Redo: ${out}`)
