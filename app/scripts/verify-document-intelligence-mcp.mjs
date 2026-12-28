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
const scan = path.join(root, 'scan.pdf')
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
for p in sys.argv[1:3]:
    c = Canvas(p, pagesize=(612, 792))
    c.drawString(72, 720, 'Account')
    c.drawRightString(420, 720, 'Amount')
    c.drawString(72, 700, 'Cash')
    c.drawRightString(420, 700, '$5,000.00')
    c.drawString(72, 680, 'Total')
    c.drawRightString(420, 680, '$5,000.00')
    c.showPage()
    c.save()

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from workpaper_engine.document_intelligence.font_assets import resolve_font_path
font = ImageFont.truetype(str(resolve_font_path()[0]), 72)
image = Image.new('RGB', (1400, 1700), 'white')
ImageDraw.Draw(image).text((140, 230), 'Rent 320.41', font=font, fill='black')
c = Canvas(sys.argv[3], pagesize=(595, 842))
c.drawImage(ImageReader(image), 0, 0, width=595, height=842)
c.showPage()
c.save()
`,
      pdf,
      deniedPdf,
      scan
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

  const tools = (await client.listTools()).tools
  const toolNames = tools.map((t) => t.name)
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
  // 4. A proposed OCR correction lives only in caller memory, even across real sidecar invocations.
  const correction = tools.find(t => t.name === 'document_ocr_correct_word')
  assert(correction?.inputSchema.required.includes('expected_sha256'))
  assert(correction.inputSchema.required.includes('source_box'))
  assert(!('reviewer' in correction.inputSchema.properties))
  assert.match(correction.description, /caller memory only/)
  const scanHash = sha(scan)
  const readWord = async () => {
    const response = await client.callTool({ name: 'document_ocr_run', arguments: { path: scan } })
    assert(!response.isError, JSON.stringify(response))
    const { result } = JSON.parse(response.content[0].text)
    assert.equal(result.fileSha256, scanHash)
    const word = result.pages.items[0].words.find(w => w.text === 'Rent')
    assert(word, 'Fresh OCR must read the original printed Rent')
    return word
  }
  const word = await readWord()
  const request = { path: scan, expected_sha256: scanHash, page_index: 0,
    word_id: word.wordId, source_box: word.box, original_text: word.text, corrected_text: 'Rentals' }
  const propose = changes => client.callTool({ name: correction.name, arguments: { ...request, ...changes } })
  const unbound = await propose({ expected_sha256: undefined })
  assert(unbound.isError, 'Missing expected_sha256 must refuse the proposal')
  for (const source_box of [undefined, [0, 0, 1], [0, 0, 1, 1.1], [0, 0, '1', 1]]) {
    const invalid = await propose({ source_box })
    assert(invalid.isError, 'Missing or malformed source rectangle must refuse the proposal')
  }
  const shifted = [...word.box]
  shifted[0] = (shifted[0] + shifted[2]) / 2
  for (const [changes, code] of [
    [{ source_box: shifted }, 'STALE_OCR_WORD'],
    [{ path: deniedPdf, expected_sha256: sha(deniedPdf) }, 'PATH_OUTSIDE_APPROVED_ROOTS'],
    [{ expected_sha256: '0'.repeat(64) }, 'STALE_DOCUMENT_SHA256'],
    [{ original_text: 'Utilities' }, 'STALE_OCR_WORD']
  ]) {
    const refusal = await propose(changes)
    assert(refusal.isError, `Expected ${code}`)
    assert.equal(JSON.parse(refusal.content[0].text).error.code, code)
  }
  const proposal = await propose({ reviewer: 'SyntheticReviewer' })
  assert(!proposal.isError, JSON.stringify(proposal))
  const { untrustedDocumentData, result: edit } = JSON.parse(proposal.content[0].text)
  assert.equal(untrustedDocumentData, true)
  assert.equal(edit.sessionOnly, true)
  assert.equal(edit.fileSha256, scanHash)
  assert.equal(edit.pageIndex, 0)
  assert.equal(edit.wordId, word.wordId)
  assert.equal(edit.originalText, 'Rent')
  assert.equal(edit.correctedText, 'Rentals')
  assert.equal(edit.sourceRef.fileSha256, scanHash)
  assert.equal(edit.sourceRef.pageIndex, 0)
  assert.equal(edit.sourceRef.provenance, 'ocr')
  assert.deepEqual(edit.sourceRef.box, word.sourceRef.box)
  assert(!JSON.stringify(edit).includes('SyntheticReviewer'))
  assert.equal(sha(scan), scanHash)
  const fresh = await readWord()
  assert.equal(fresh.wordId, word.wordId)
  assert.equal(fresh.text, word.text)
  assert.deepEqual(fresh.sourceRef.box, word.sourceRef.box)
  console.log('verify-document-intelligence-mcp: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
