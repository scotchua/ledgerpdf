/** Build a one-page synthetic binder with two distinct rows of the same amount. */
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const source = path.resolve(process.argv[2])
const output = path.resolve(process.argv[3])
const access = isolatedAgentAccess(path.join(path.dirname(output), 'agent-profile'), [path.dirname(output)])
const client = new Client({ name: 'same-page-evidence-fixture', version: '1' })
await client.connect(new StdioClientTransport({ command: process.execPath,
  args: [path.join(app, 'out/mcp-server.cjs')],
  env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))

async function call(name, args = {}) {
  const result = await client.callTool({ name, arguments: args })
  const body = (result.content ?? []).map((item) => item.text ?? '').join('\n')
  if (result.isError) throw new Error(`${name}: ${body}`)
  return body
}

try {
  await call('binder_add_pdfs', { paths: [source] })
  const pageId = (await call('binder_status')).match(/\bpg_\d+\b/)?.[0]
  if (!pageId) throw new Error('Synthetic page did not import')
  const found = await call('binder_find', { pageId, query: '8,175.00' })
  const rows = found.split('\n').filter((line) => line.includes('hitId '))
  const current = rows.find((line) => line.includes('Current receipt'))
  const comparative = rows.find((line) => line.includes('Comparative receipt'))
  if (!current || !comparative) throw new Error(`Duplicate rows were not distinguished: ${found}`)
  const hit = (line) => line.match(/hitId ([a-f0-9]{64})/)?.[1]
  await call('binder_foot', {
    pageId, label: 'Same-page receipts', amounts: ['8,175.00', '8,175.00'],
    sources: [
      { pageId, hitId: hit(current), context: 'Current receipt' },
      { pageId, hitId: hit(comparative), context: 'Comparative receipt' }
    ],
    expectedTotal: '16,350.00', nx: 0.2, ny: 0.72
  })
  await call('binder_place_mark', { pageId, kind: 'text', text: 'NAV', nx: 0.88, ny: 0.14,
    note: 'Distant navigation target' })
  await call('binder_save', { path: output })
  process.stdout.write(JSON.stringify({ pageId, output }))
} finally {
  await client.close()
}
