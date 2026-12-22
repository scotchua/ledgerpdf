/**
 * Stage 1 Acceptance Test: real stdio MCP server verifying EVERY escape listed in C1,
 * strict unknown-key refusal, nested-input SHA-256 binding (C2), and marks/cleanup preview tools.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const engine = path.resolve(app, '../engine')
const python = path.join(engine, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

const approved = mkdtempSync(path.join(os.tmpdir(), 'prod-s1-ok-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'prod-s1-outside-'))
const access = isolatedAgentAccess(approved, [approved])
const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

function makePdf(target, label) {
  const res = spawnSync(python, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], invariant=1)
c.setFont("Helvetica", 11)
c.drawString(54, 720, sys.argv[2])
c.showPage()
c.save()
`, target, label], { cwd: engine, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr)
}

function makePng(target) {
  const res = spawnSync(python, ['-c', `
from PIL import Image
import sys
Image.new("RGB", (60, 40), (200, 100, 50)).save(sys.argv[1])
`, target], { cwd: engine, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr)
}

const client = new Client({ name: 'production-stage1-mcp-verifier', version: '1.0.0' })
const checks = []

async function callExpectError(label, tool, args) {
  const reply = await client.callTool({ name: tool, arguments: args })
  const text = reply.content.map((c) => c.text || '').join('')
  assert.equal(Boolean(reply.isError), true, `[${label}] expected error but succeeded: ${text}`)
  checks.push({ label, status: 'refused', msg: text.slice(0, 140) })
}

async function callOk(label, tool, args) {
  const reply = await client.callTool({ name: tool, arguments: args })
  const text = reply.content.map((c) => c.text || '').join('')
  assert.equal(Boolean(reply.isError), false, `[${label}] unexpected error: ${text}`)
  checks.push({ label, status: 'ok' })
  return JSON.parse(text)
}

try {
  const inPdf = path.join(approved, 'in.pdf')
  const nestedPdf = path.join(approved, 'nested.pdf')
  const outPdf = path.join(approved, 'out.pdf')
  const outDir = path.join(approved, 'out_dir')
  const outTxt = path.join(approved, 'note.txt')

  const outsidePdf = path.join(outside, 'secret.pdf')
  const outsideTxt = path.join(outside, 'secret.txt')
  const outsideImg = path.join(outside, 'secret.png')
  const outsideDir = path.join(outside, 'escape_dir')
  const outsideCkpt = path.join(outside, 'secret.ckpt.json')
  const outsideCancel = path.join(outside, 'cancel.flag')

  makePdf(inPdf, 'Approved Doc 1 $8,175.00')
  makePdf(nestedPdf, 'Approved Nested Doc $250.00')
  writeFileSync(outTxt, 'approved attachment')
  makePdf(outsidePdf, 'OUTSIDE SECRET')
  writeFileSync(outsideTxt, 'OUTSIDE SECRET TEXT')
  makePng(outsideImg)
  writeFileSync(outsideCkpt, '{"keep":"outside"}\n')

  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [path.join(app, 'out/mcp-server.cjs')],
    env: {
      ...process.env,
      ...access.env,
      WPT_NO_LIVE: '1',
      WPT_PRODUCTION_HANDOFF_FILE: path.join(approved, 'handoffs.json')
    }
  }))

  // C1 Escape 1: files[].sourcePath outside approved root
  await callExpectError('C1 files[].sourcePath', 'production_operation_preview', {
    operation: 'production_portfolio_create',
    output: outPdf,
    params: { files: [{ sourcePath: outsidePdf }] }
  })
  assert(!existsSync(outPdf))

  // C1 Escape 2: attachment_path outside approved root
  await callExpectError('C1 attachment_path', 'production_operation_preview', {
    operation: 'production_attachments_add',
    path: inPdf,
    output: outPdf,
    params: { attachment_path: outsideTxt }
  })
  assert(!existsSync(outPdf))

  // C1 Escape 3: items[].sourcePath outside approved root
  await callExpectError('C1 items[].sourcePath', 'production_operation_preview', {
    operation: 'production_assemble',
    output: outPdf,
    params: { items: [{ kind: 'document', sourcePath: outsidePdf }] }
  })
  assert(!existsSync(outPdf))

  // C1 Escape 4: output_dir outside approved root
  await callExpectError('C1 output_dir', 'production_operation_preview', {
    operation: 'production_bates_batch',
    output_dir: outsideDir,
    params: { documents: [{ sourcePath: inPdf }] }
  })
  assert(!existsSync(outsideDir))

  // C1 Escape 5: documents[].outputName "../escaped.pdf"
  await callExpectError('C1 documents[].outputName traversal', 'production_operation_preview', {
    operation: 'production_bates_batch',
    output_dir: outDir,
    params: { documents: [{ sourcePath: inPdf, outputName: '../escaped.pdf' }] }
  })
  assert(!existsSync(path.join(approved, 'escaped.pdf')))

  // C1 Escape 6: checkpoint_path outside approved root
  await callExpectError('C1 checkpoint_path', 'production_operation_preview', {
    operation: 'production_workflow_run',
    output_dir: outDir,
    params: {
      workflow_id: 'optimize-financial-statements-email',
      input_paths: [inPdf],
      checkpoint_path: outsideCkpt
    }
  })
  assert.equal(readFileSync(outsideCkpt, 'utf8'), '{"keep":"outside"}\n')

  // C1 Escape 7a: watermark.imagePath outside approved root (on read-only marks preview)
  await callExpectError('C1 watermark.imagePath', 'production_marks_preview', {
    path: inPdf,
    watermark: { kind: 'image', imagePath: outsideImg }
  })

  // C1 Escape 7b: watermark.pdfPath outside approved root (on write preview)
  await callExpectError('C1 watermark.pdfPath', 'production_operation_preview', {
    operation: 'production_marks_apply',
    path: inPdf,
    output: outPdf,
    params: { watermark: { kind: 'pdf', pdfPath: outsidePdf } }
  })

  // C1 Escape 8: embedded_files[].path outside approved root
  await callExpectError('C1 embedded_files[].path', 'production_operation_preview', {
    operation: 'production_pdfa_convert',
    path: inPdf,
    output: outPdf,
    params: { profile: 'pdfa-3b', embedded_files: [{ path: outsideTxt }] }
  })

  // C1 Escape 9: cancel_flag_path outside approved root
  await callExpectError('C1 cancel_flag_path', 'production_operation_preview', {
    operation: 'production_workflow_run',
    output_dir: outDir,
    params: {
      workflow_id: 'optimize-financial-statements-email',
      input_paths: [inPdf],
      cancel_flag_path: outsideCancel
    }
  })

  // C1 Escape 10: unknown key in params
  await callExpectError('C1 unknown key', 'production_operation_preview', {
    operation: 'production_optimize',
    path: inPdf,
    output: outPdf,
    params: { profile: 'office', rogueFlag: true }
  })

  // C2: missing output_dir on dir-output op refused cleanly (never KeyError)
  await callExpectError('C2 missing output_dir', 'production_operation_preview', {
    operation: 'production_bates_batch',
    params: { documents: [{ sourcePath: inPdf }] }
  })

  // C2: nested input modified between preview and apply MUST refuse SOURCE_CHANGED
  const prevAsm = await callOk('C2 assemble preview', 'production_operation_preview', {
    operation: 'production_assemble',
    output: outPdf,
    params: { items: [{ kind: 'document', sourcePath: inPdf }, { kind: 'document', sourcePath: nestedPdf }] }
  })
  assert.equal(prevAsm.inputHashes[realpathSync(nestedPdf)], sha(nestedPdf))
  // Mutate nestedPdf!
  makePdf(nestedPdf, 'TAMPERED NESTED DOC')
  await callExpectError('C2 nested input changed after preview', 'production_operation_apply', {
    previewId: prevAsm.previewId,
    expected_sha256: prevAsm.sourceSha256,
    userConfirmed: true
  })
  assert(!existsSync(outPdf), 'Mutated nested input must never produce output PDF')

  // C2: real read-only marks & cleanup preview MCP tools work on approved PDF
  const mp = await callOk('C2 marks preview', 'production_marks_preview', {
    path: inPdf,
    header_footer: { header: { left: 'DRAFT' } }
  })
  assert.ok(mp.previewPngBase64 && mp.previewPngBase64.length > 100)

  const cp = await callOk('C2 cleanup preview', 'production_cleanup_preview', {
    path: inPdf,
    page_index: 0,
    options: { normalizeBackground: true }
  })
  assert.ok(cp.afterPngBase64 && cp.afterPngBase64.length > 100)

  console.log(JSON.stringify({ ok: true, checksPassed: checks.length, checks: checks.map((c) => `${c.label}:${c.status}`) }))
} finally {
  await client.close().catch(() => {})
  rmSync(approved, { recursive: true, force: true })
  rmSync(outside, { recursive: true, force: true })
  access.cleanup?.()
}
