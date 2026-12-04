/** Create a disposable synthetic binder for the opt-in hidden Electron check. */
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repo = path.resolve(app, '..')
const output = path.resolve(process.argv[2])
const access = isolatedAgentAccess(path.join(path.dirname(output), 'profile-access'),
  [path.join(repo, 'spike', 'fixtures'), path.dirname(output)])
const client = new Client({ name: 'mark-navigation-fixture', version: '1' })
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
  await call('binder_add_pdfs', { paths: [path.join(repo, 'spike', 'fixtures', 'fixture_a.pdf'),
    path.join(repo, 'spike', 'fixtures', 'fixture_b.pdf')] })
  const pages = [...(await call('binder_status')).matchAll(/\bpg_\d+\b/g)].map((match) => match[0])
  if (pages.length !== 6) throw new Error(`Expected six synthetic pages, got ${pages.length}`)
  for (let index = 0; index < 110; index++) {
    await call('binder_place_mark', { pageId: pages[0], kind: 'tick',
      nx: 0.08 + (index % 10) * 0.085, ny: 0.08 + Math.floor(index / 10) * 0.07 })
  }
  await call('binder_place_mark', { pageId: pages[0], kind: 'text', text: 'GL',
    nx: 0.05, ny: 0.92, note: 'First custom stamp' })
  await call('binder_place_mark', { pageId: pages[2], kind: 'text', text: 'GL',
    nx: 0.95, ny: 0.08, note: 'Middle page far edge' })
  await call('binder_place_mark', { pageId: pages[5], kind: 'text', text: 'GL',
    nx: 0.95, ny: 0.93, note: 'Last page far edge' })
  await call('binder_save', { path: output })
  const inventory = JSON.parse(await call('binder_mark_inventory', { token: 'GL' }))
  if (inventory.total !== 3) throw new Error('Custom stamp fixture is incomplete')
  process.stdout.write(JSON.stringify({ output, count: 113,
    first: inventory.marks[0], middle: inventory.marks[1], last: inventory.marks[2] }))
} finally {
  await client.close()
}
