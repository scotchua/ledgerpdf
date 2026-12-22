import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const engine = path.resolve(app, '../engine')
const python = path.join(engine, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const reportOut = process.env.PROD_MCP_REPORT || ''

const root = mkdtempSync(path.join(os.tmpdir(), 'prod-mcp-approved-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'prod-mcp-outside-'))
const source = path.join(root, 'statement.pdf')
const optOut = path.join(root, 'statement_optimized.pdf')
const access = isolatedAgentAccess(root, [root])
const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')
const transcript = []

function makeFixture(target) {
  const res = spawnSync(python, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], invariant=1)
c.setTitle("Synthetic Financial Statement")
c.setFont("Helvetica", 11)
c.drawString(54, 720, "Cash $8,175.00  Variance $250.00  Negative (1,234.56)")
c.drawString(54, 700, "Duplicate ref: $8,175.00")
c.showPage()
c.save()
`, target], { cwd: engine, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr)
}

const client = new Client({ name: 'production-mcp-verifier', version: '1.0.0' })

async function call(name, args, expectError = false) {
  const reply = await client.callTool({ name, arguments: args })
  const text = reply.content.map((c) => c.text || '').join('')
  assert.equal(Boolean(reply.isError), expectError, `${name} unexpected isError=${reply.isError}: ${text}`)
  transcript.push({ tool: name, expectError, isError: Boolean(reply.isError), preview: text.slice(0, 240) })
  if (expectError) return text
  return JSON.parse(text)
}

try {
  makeFixture(source)
  const originalSha = sha(source)
  const outsidePdf = path.join(outside, 'blocked.pdf')
  copyFileSync(source, outsidePdf)

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [path.join(app, 'out/mcp-server.cjs')],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  })
  await client.connect(transport)

  const listed = await client.listTools()
  const names = new Set(listed.tools.map((t) => t.name))
  for (const required of [
    'production_space_analyze',
    'production_page_boxes_inspect',
    'production_a11y_audit',
    'production_a11y_tree',
    'production_standards_inspect',
    'production_preflight_profile',
    'production_attachments_inspect',
    'production_cleanup_classify',
    'production_cleanup_blanks',
    'production_workflows_list',
    'production_operation_preview',
    'production_operation_apply',
    'production_handoff_propose',
    'production_handoff_list'
  ]) {
    assert(names.has(required), `Missing MCP tool: ${required}`)
  }

  // 1. List all 20 predefined workflows
  const wfs = await call('production_workflows_list', {})
  assert.equal(wfs.workflows.length, 20, `Expected 20 workflows, got ${wfs.workflows.length}`)

  // 2. Read-only inspections
  const space = await call('production_space_analyze', { path: source })
  assert.equal(space.pageCount, 1)
  const boxes = await call('production_page_boxes_inspect', { path: source })
  assert.equal(boxes.pageCount, 1)
  const a11y = await call('production_a11y_audit', { path: source })
  assert.equal(a11y.pdfUaCompliant, false)
  const std = await call('production_standards_inspect', { path: source })
  assert(std.pdfVersion)
  const pf = await call('production_preflight_profile', { path: source, profile: 'pdfa-2b' })
  assert(Array.isArray(pf.issues))
  const cls = await call('production_cleanup_classify', { path: source })
  assert.equal(cls.pages[0].classification, 'native_text')

  // 3. Unapproved path refusal
  await call('production_space_analyze', { path: outsidePdf }, true)

  // 4. In-place overwrite refusal
  await call('production_operation_preview', {
    operation: 'production_optimize',
    path: source,
    output: source,
    params: { profile: 'office' }
  }, true)

  // 5. Preview -> stale SHA refusal -> valid apply
  const prev = await call('production_operation_preview', {
    operation: 'production_optimize',
    path: source,
    output: optOut,
    params: { profile: 'office' }
  })
  assert.equal(prev.sourceSha256, originalSha)
  await call('production_operation_apply', {
    previewId: prev.previewId,
    expected_sha256: 'f'.repeat(64),
    userConfirmed: true
  }, true)
  assert(!existsSync(optOut), 'Stale SHA must not write output')

  const applied = await call('production_operation_apply', {
    previewId: prev.previewId,
    expected_sha256: originalSha,
    userConfirmed: true
  })
  assert(existsSync(optOut), 'Optimized output PDF missing')
  assert.equal(sha(source), originalSha, 'Source PDF must remain untouched')
  assert(applied.afterBytes > 0)

  // Reusing consumed previewId must fail
  await call('production_operation_apply', {
    previewId: prev.previewId,
    expected_sha256: originalSha,
    userConfirmed: true
  }, true)

  // 6. Agent-to-desktop handoff queue
  const prop = await call('production_handoff_propose', {
    operation: 'production_cleanup_apply',
    path: source,
    output: path.join(root, 'cleanup_handoff.pdf'),
    reason: 'Request human approval before adaptive B&W cleanup',
    params: { options: { adaptiveBw: true } }
  })
  assert.equal(prop.queued, true)
  assert.equal(prop.handoff.status, 'pending')
  const hlist = await call('production_handoff_list', {})
  assert(hlist.proposals.some((h) => h.id === prop.handoff.id))

  if (reportOut) {
    mkdirSync(path.dirname(reportOut), { recursive: true })
    writeFileSync(reportOut, JSON.stringify({
      ok: true,
      toolCount: [...names].filter((n) => n.startsWith('production_')).length,
      workflowCount: wfs.workflows.length,
      sourcePreservedSha256: originalSha,
      appliedAfterBytes: applied.afterBytes,
      transcript
    }, null, 2) + '\n', 'utf-8')
  }
  console.log(`PASS verify-production-mcp: ${transcript.length} calls verified, 20 workflows, preview-before-write & handoff queue OK`)
} finally {
  await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(outside, { recursive: true, force: true })
  access.cleanup?.()
}
