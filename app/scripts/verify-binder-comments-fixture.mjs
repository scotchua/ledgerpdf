/**
 * Disposable synthetic binder for the opt-in hidden Electron comments check.
 *
 * Usage: node verify-binder-comments-fixture.mjs OUTPUT_BINDER.pdf
 * Writes comments.pdf and geometry.pdf (synthetic sources) next to the binder,
 * builds a saved binder through the public MCP server, and prints JSON with the
 * page ids, the public listing it expects the desktop panel to match, and the
 * LedgerPDF mark that must stay untouched.
 */
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const engine = path.resolve(app, '../engine')
const py = path.join(engine, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const output = path.resolve(process.argv[2])
const folder = path.dirname(output)
const comments = path.join(folder, 'comments.pdf')
const geometry = path.join(folder, 'geometry.pdf')

for (const [script, target] of [[path.resolve(app, '../ipad/Tests/make_comments_fixture.py'), comments],
  [path.join(app, 'scripts/lib/geometry_comments_fixture.py'), geometry]]) {
  const run = spawnSync(py, [script, target], { cwd: engine, encoding: 'utf8', env: { ...process.env, PYTHONPATH: engine } })
  if (run.status !== 0) throw new Error(`fixture generation failed: ${run.stderr || run.stdout}`)
}
// The reopened desktop session rebuilds source snapshots and normalizes a malformed page
// reference into a visible row. Drop that one annotation so raw and rebuilt rows agree.
const clean = spawnSync(py, [path.join(app, 'scripts/lib/drop_malformed_comment.py'), comments], { cwd: engine, encoding: 'utf8' })
if (clean.status !== 0) throw new Error(`fixture cleanup failed: ${clean.stderr || clean.stdout}`)

const access = isolatedAgentAccess(path.join(folder, 'profile-access'), [folder])
const client = new Client({ name: 'binder-comments-fixture', version: '1' })
await client.connect(new StdioClientTransport({ command: process.execPath,
  args: [path.join(app, 'out', 'mcp-server.cjs')],
  env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
async function call(name, args = {}) {
  const result = await client.callTool({ name, arguments: args })
  const body = (result.content ?? []).map((part) => part.text ?? '').join('\n')
  if (result.isError) throw new Error(`${name}: ${body}`)
  return body
}
try {
  await call('binder_new')
  await call('binder_add_pdfs', { paths: [comments, geometry] })
  const pages = [...new Set([...(await call('binder_status')).matchAll(/\bpg_\d+\b/g)].map((match) => match[0]))]
  if (pages.length !== 6) throw new Error(`Expected six synthetic pages, got ${pages.length}`)
  // A LedgerPDF workpaper mark on a commented page. Comments must never touch it.
  await call('binder_place_mark', { pageId: pages[0], kind: 'text', text: 'GL', nx: 0.5, ny: 0.5, note: 'Workpaper mark' })
  const marks = JSON.parse(await call('binder_mark_inventory', { token: 'GL' }))
  if (marks.total !== 1) throw new Error('The workpaper mark fixture is incomplete')
  const listing = JSON.parse(await call('binder_comments', { limit: 100 }))
  if (listing.count !== 8 || listing.nextCursor) throw new Error(`Unexpected comment count ${listing.count}`)
  await call('binder_save', { path: output })
  process.stdout.write(JSON.stringify({ output, comments, geometry, pages, mark: marks.marks[0],
    rows: listing.comments.map((row) => ({ id: row.id, pageId: row.pageId, kind: row.kind, binderPage: row.binderPage,
      sourcePage: row.sourcePage, contents: row.contents ?? null, author: row.author ?? null, rect: row.rect, quads: row.quads ?? [] })) }))
} finally {
  await client.close()
}
