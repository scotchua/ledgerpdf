/** Public stdio MCP acceptance for Document Intelligence tools registered on app/src/mcp/server.ts (M53 & M72). */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '..', 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
assert(existsSync(SERVER), 'run npm run build:mcp first')

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-docintel-mcp-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-docintel-denied-'))
const pdf = path.join(root, 'schedule.pdf')
const deniedPdf = path.join(deniedRoot, 'secret.pdf')
const outXlsx = path.join(root, 'schedule.xlsx')
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

let client
try {
  const mk = spawnSync(
    PY,
    [
      '-c',
      `
import sys
from reportlab.pdfgen.canvas import Canvas
for p in sys.argv[1:]:
    c = Canvas(p, pagesize=(612, 792))
    c.drawString(72, 720, 'Account')
    c.drawRightString(420, 720, 'Amount')
    c.drawString(72, 700, 'Cash')
    c.drawRightString(420, 700, '$5,000.00')
    c.drawString(72, 680, 'Total')
    c.drawRightString(420, 680, '$5,000.00')
    c.showPage()
    c.save()
`,
      pdf,
      deniedPdf
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(mk.status, 0, mk.stderr)
  const origHash = sha(pdf)

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  })
  client = new Client({ name: 'wpt-docintel-mcp-check', version: '1.0.0' })
  await client.connect(transport)

  const toolNames = (await client.listTools()).tools.map((t) => t.name)
  assert(toolNames.includes('document_analyze'), 'document_analyze must be registered in production MCP server')
  assert(toolNames.includes('document_export_excel'), 'document_export_excel must be registered in production MCP server')

  // 1. Analyze allowed PDF
  const analyzed = await client.callTool({ name: 'document_analyze', arguments: { path: pdf } })
  assert(!analyzed.isError, `document_analyze failed: ${JSON.stringify(analyzed)}`)

  // 2. Deny outside-root PDF
  const denied = await client.callTool({ name: 'document_analyze', arguments: { path: deniedPdf } })
  assert(denied.isError, 'Outside-root PDF must be denied!')

  // 3. Preview -> confirm Excel export, then verify replay blocked & original untouched
  const prev = await client.callTool({
    name: 'document_export_excel',
    arguments: { path: pdf, output_path: outXlsx, overwrite: false, preview_only: true }
  })
  assert(!prev.isError)
  const prevJson = JSON.parse(prev.content.map((c) => c.text ?? '').join('\n'))
  const token = prevJson.result.confirmToken
  assert(token, 'preview must issue confirmToken')

  const conf = await client.callTool({
    name: 'document_export_excel',
    arguments: { path: pdf, output_path: outXlsx, overwrite: false, confirm_token: token }
  })
  assert(!conf.isError)
  assert(existsSync(outXlsx))
  assert.equal(sha(pdf), origHash, 'Original PDF must remain unchanged!')

  const replay = await client.callTool({
    name: 'document_export_excel',
    arguments: { path: pdf, output_path: outXlsx, overwrite: false, confirm_token: token }
  })
  assert(replay.isError, 'Replayed confirm_token must be refused!')
  console.log('verify-document-intelligence-mcp: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
