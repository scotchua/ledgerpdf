/** Drive the public memory tool against the hidden Electron acceptance fixture. */
import assert from 'node:assert/strict'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './isolated-agent-access.mjs'

const [command, root, json] = process.argv.slice(2)
if (command === 'profile') {
  console.log(JSON.stringify(isolatedAgentAccess(root, [root]).env))
} else {
  assert.equal(command, 'memory')
  const client = new Client({ name: 'live-memory-verification', version: '1' })
  try {
    await client.connect(new StdioClientTransport({
      command: process.execPath, args: [path.resolve('out/mcp-server.cjs')], env: { ...process.env }
    }))
    const status = await client.callTool({ name: 'binder_status', arguments: {} })
    assert(status.content.some((part) => part.text?.includes('LIVE')), 'test must use the real desktop owner')
    const result = await client.callTool({ name: 'binder_calculator_memory', arguments: JSON.parse(json) })
    console.log(JSON.stringify({ error: !!result.isError, text: result.content.map((part) => part.text).join('\n') }))
  } finally {
    await client.close()
  }
}
