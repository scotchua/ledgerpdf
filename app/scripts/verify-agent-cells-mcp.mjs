// What an agent reads from a spreadsheet page must be the figures that were
// imported, column by column. Synthetic files only. Run after build:mcp.
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const root = await mkdtemp(path.join(tmpdir(), 'ledgerpdf-cells-'))
const approved = path.join(root, 'approved')
await mkdir(approved)
const access = isolatedAgentAccess(path.join(root, 'profile'), [approved])
const client = new Client({ name: 'agent-cells', version: '1' })
const call = async (name, args) => {
  const result = await client.callTool({ name, arguments: args })
  return { error: !!result.isError, text: result.content.map((part) => part.text).join('\n') }
}

try {
  const twice = path.join(approved, 'twice.csv')
  const changed = path.join(approved, 'adjustment.csv')
  const original = 'Item,Amount\r\nReserve,12.50\r\n'
  await writeFile(twice, 'Item,Amount,Amount\r\nReserve,"(1,234.50)",75.00\r\n')
  await writeFile(changed, original)
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(app, 'out', 'mcp-server.cjs')], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const imported = await call('binder_add_pdfs', { paths: [twice, changed] })
  const pages = imported.text.match(/\bpg_\d+\b/g)
  assert.equal(pages?.length, 2, imported.text)

  const cells = await call('binder_read_cells', { pageId: pages[0] })
  assert.match(cells.text, /Item \| Amount \| Amount \(2\)/)
  assert.match(cells.text, /Reserve \| \(1,234\.50\) \| 75\.00/)
  console.log('PASS two columns named Amount keep their own figures')

  for (const tool of ['binder_read_cells', 'binder_read_page']) {
    await writeFile(changed, original)
    const before = await call(tool, { pageId: pages[1] })
    assert.match(before.text, /12\.50/)
    await writeFile(changed, original.replace('12.50', '87.50'))
    const after = await call(tool, { pageId: pages[1] })
    assert(after.error, after.text)
    assert.match(after.text, /adjustment\.csv changed after it was added to this binder/)
    assert.doesNotMatch(after.text, /87\.50/)
    console.log(`PASS ${tool} refuses a file that changed after import`)
  }
} finally {
  await client.close()
  await rm(root, { recursive: true, force: true, maxRetries: 5 })
}
