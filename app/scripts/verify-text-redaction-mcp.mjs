import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

// LPDF-DP-7 verification: MCP search -> preview (returns preview_id) -> apply end-to-end.
const here = path.dirname(fileURLToPath(import.meta.url))
const APP = path.resolve(here, '..')
const REPO = path.resolve(APP, '..')
const PY = path.join(REPO, 'engine', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')

const work = mkdtempSync(path.join(os.tmpdir(), 'lpdf-mcp-redact-'))
const access = isolatedAgentAccess(path.join(work, 'agent-profile'), [work])
const srcPdf = path.join(work, 'synthetic_sensitive.pdf')
const outPdf = path.join(work, 'synthetic_redacted.pdf')

try {
  execFileSync(PY, [
    '-c',
    `from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
c = canvas.Canvas(${JSON.stringify(srcPdf)}, pagesize=letter)
c.setFont("Helvetica", 11)
c.drawString(72, 720, "Synthetic SSN: 900-12-3456   Keep: $4,200.00")
c.save()
`
  ])
  const origBytes = readFileSync(srcPdf)

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', LEDGERPDF_TOOLS: '' }
  })
  const client = new Client({ name: 'wpt-text-redaction-mcp-check', version: '1.0.0' })
  await client.connect(transport)

  const { tools } = await client.listTools()
  const toolNames = tools.map((t) => t.name)
  assert.ok(toolNames.includes('pdf_search_sensitive_text'), 'missing pdf_search_sensitive_text')
  assert.ok(toolNames.includes('pdf_redact_sensitive_text_preview'), 'missing pdf_redact_sensitive_text_preview')
  assert.ok(toolNames.includes('pdf_redact_sensitive_text_apply'), 'missing pdf_redact_sensitive_text_apply')

  const callJson = async (name, args) => {
    const res = await client.callTool({ name, arguments: args })
    const body = (res.content ?? []).map((c) => c.text ?? '').join('\n')
    return { isError: !!res.isError, text: body, json: res.isError ? null : JSON.parse(body) }
  }

  const search = await callJson('pdf_search_sensitive_text', { path: srcPdf, patterns: ['ssn'] })
  assert.equal(search.isError, false, search.text)
  assert.equal(search.json.matchCount, 1)
  const matchId = search.json.matches[0].matchId

  const preview = await callJson('pdf_redact_sensitive_text_preview', {
    path: srcPdf,
    patterns: ['ssn'],
    approved_match_ids: [matchId],
    expected_sha256: search.json.source_sha256
  })
  assert.equal(preview.isError, false, preview.text)
  assert.equal(typeof preview.json.preview_id, 'string')
  assert.ok(preview.json.preview_id.length >= 16)
  assert.equal(existsSync(outPdf), false)

  const apply = await callJson('pdf_redact_sensitive_text_apply', {
    path: srcPdf,
    output_path: outPdf,
    patterns: ['ssn'],
    approved_match_ids: [matchId],
    preview_id: preview.json.preview_id,
    expected_sha256: search.json.source_sha256
  })
  assert.equal(apply.isError, false, apply.text)
  assert.equal(apply.json.verification.verified, true)
  assert.equal(existsSync(outPdf), true)
  assert.equal(readFileSync(srcPdf).equals(origBytes), true)
  assert.equal(readFileSync(outPdf).includes(Buffer.from('900-12-3456')), false)

  // Path guard: preview outside approved folder must be refused
  const outside = await callJson('pdf_redact_sensitive_text_preview', {
    path: path.join(REPO, 'README.md'),
    patterns: ['ssn']
  })
  assert.equal(outside.isError, true)

  await client.close()
  console.log(JSON.stringify({ ok: true, previewIdLen: preview.json.preview_id.length, verified: true }))
} finally {
  rmSync(work, { recursive: true, force: true })
}
