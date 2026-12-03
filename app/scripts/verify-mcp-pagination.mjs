/** Headless public-API regression for a real 500-page synthetic binder. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-pages-'))
const source = path.join(dir, 'five-hundred.pdf')
const scanSource = path.join(dir, 'scanned-workpaper.pdf')
const profile = isolatedAgentAccess(dir, [dir])
const env = { ...process.env, ...profile.env, WPT_NO_LIVE: '1', WPT_OCR_ENGINE: 'tesseract' }
const created = spawnSync(buildPython(), ['-c', `
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
import pikepdf
import pypdfium2 as pdfium
import os
import sys
c = Canvas(sys.argv[1], pagesize=(612, 792))
for n in range(1, 501):
    c.drawString(64, 710, f'Synthetic source page {n}')
    if n == 498:
        c.drawString(64, 620, 'Counter')
        c.drawString(124, 620, 'turned')
        c.drawString(175, 620, 'row')
    if n == 499:
        # These drawing operations run right to left. The visible row is
        # "Rotated source row" only after coordinate-based reading order.
        c.drawString(180, 620, 'row')
        c.drawString(124, 620, 'source')
        c.drawString(64, 620, 'Rotated')
    if n == 500:
        c.drawString(64, 620, 'Taxable interest 84,200.00')
        c.drawString(64, 585, 'Other amount 84,200.00')
        c.drawString(64, 550, 'Separated')
        c.drawString(64, 520, 'words')
        c.drawString(64, 480, 'Statement of Account as of 2024')
        c.drawString(64, 445, 'Mirror')
        c.drawString(64, 420, 'phrase')
        c.drawString(64, 395, 'Mirror phrase')
    c.showPage()
c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.pages[497].Rotate = 270
    pdf.pages[498].Rotate = 90
    pdf.save(sys.argv[1] + '.rotated')
os.replace(sys.argv[1] + '.rotated', sys.argv[1])
text_pdf = sys.argv[2] + '.text.pdf'
scan_text = Canvas(text_pdf, pagesize=(612, 792))
scan_text.setFont('Helvetica', 24)
scan_text.drawString(64, 620, 'Scanned ledger phrase 4827.63')
scan_text.save()
doc = pdfium.PdfDocument(text_pdf)
image = doc[0].render(scale=3).to_pil().convert('RGB')
doc.close()
scan = Canvas(sys.argv[2], pagesize=(612, 792))
scan.drawImage(ImageReader(image), 0, 0, width=612, height=792)
scan.save()
os.remove(text_pdf)
`, source, scanSource], { encoding: 'utf8' })
assert.equal(created.status, 0, created.stderr)

const client = new Client({ name: 'page-inventory-regression', version: '1' })
try {
  await client.connect(new StdioClientTransport({
    command: process.execPath, args: [path.join(APP, 'out/mcp-server.cjs')], env
  }))
  async function call(name, args = {}, expectError = false) {
    const result = await client.callTool({ name, arguments: args })
    const body = result.content.map((part) => part.text ?? '').join('\n')
    assert.equal(!!result.isError, expectError, `${name}: ${body}`)
    return body
  }

  assert.match(await call('binder_status', { startPage: 1 }), /Empty binder\./)
  assert.match(await call('binder_status', { startPage: 2 }, true), /outside this 0-page binder/)
  await call('binder_add_pdfs', { paths: [source] })
  const first = await call('binder_status')
  assert.match(first, /500 page\(s\)/)
  assert.equal([...first.matchAll(/\bpg_\d+\b/g)].length, 300)
  assert.match(first, /binder_status\(\{startPage:301,pageCount:300\}\)/)
  const last = await call('binder_status', { startPage: 301, pageCount: 200 })
  const lastLine = last.split('\n').find((line) => /^500\s+pg_\d+/.test(line))
  assert.ok(lastLine && lastLine.includes('p.500'), lastLine)
  const page500 = lastLine.match(/\bpg_\d+\b/)[0]
  const rotated = await call('binder_status', { startPage: 499, pageCount: 1 })
  const page499 = rotated.match(/^499\s+(pg_\d+)\s+.*p\.499/m)?.[1]
  assert.ok(page499, rotated)
  const counterRotated = await call('binder_status', { startPage: 498, pageCount: 1 })
  const page498 = counterRotated.match(/^498\s+(pg_\d+)\s+.*p\.498/m)?.[1]
  assert.ok(page498, counterRotated)
  assert.equal([...last.matchAll(/\bpg_\d+\b/g)].length, 200)
  assert.match(await call('binder_status', { startPage: 500, pageCount: 1 }),
    new RegExp(`500\\s+${page500}\\s+.*p\\.500`))

  assert.match(await call('binder_status', { startPage: 501 }, true), /outside this 500-page binder/)
  await call('binder_status', { startPage: 0 }, true)
  await call('binder_status', { pageCount: 301 }, true)
  await call('binder_status', { pageCount: 1.5 }, true)

  await call('binder_move_pages', { pageIds: [page500], beforeIndex: 0 })
  const moved = await call('binder_status', { startPage: 1, pageCount: 1 })
  assert.match(moved, new RegExp(`1\\s+${page500}\\s+.*p\\.500`),
    'permanent id and original source page survive reorder')

  const phrase = await call('binder_find', { query: 'Taxable interest', pageId: page500 })
  assert.match(phrase, new RegExp(`Taxable interest\\s+\\[page ${page500}\\s+nx `))
  const number = await call('binder_find', { query: '84,200.00', pageId: page500 })
  assert.match(number, /2 hit\(s\)/)
  assert.equal([...number.matchAll(/84,200\.00\s+\[page /g)].length, 2,
    'single-word numeric occurrence format remains unchanged')
  assert.match(await call('binder_find', { query: 'Separated words', pageId: page500 }), /No hits/)
  const suffix = await call('binder_find', { query: 'of 2024', pageId: page500 })
  assert.match(suffix, /1 hit\(s\)/)
  const suffixX = Number(suffix.match(/of 2024\s+\[page \S+\s+nx ([\d.]+)/)?.[1])
  const year = await call('binder_find', { query: '2024', pageId: page500 })
  const yearX = Number(year.match(/2024\s+\[page \S+\s+nx ([\d.]+)/)?.[1])
  assert.ok(Number.isFinite(suffixX) && Number.isFinite(yearX) && Math.abs(suffixX - yearX) < 0.04,
    `suffix phrase box must be near 2024, not widened by earlier words: ${suffix}`)
  const repeated = await call('binder_find', { query: 'Mirror phrase', pageId: page500 })
  assert.match(repeated, /1 hit\(s\)/,
    'words from separate physical rows cannot borrow a repeated phrase from another row')
  const rotatedPhrase = await call('binder_find', { query: 'Rotated source row', pageId: page499 })
  assert.match(rotatedPhrase, /1 hit\(s\)/,
    'native row and reading order survive source /Rotate and reversed drawing operations')
  const rotatedCoords = rotatedPhrase.match(/Rotated source row\s+\[page \S+\s+nx ([\d.]+)\s+ny ([\d.]+)/)
  assert.ok(rotatedCoords, rotatedPhrase)
  assert.ok(Number(rotatedCoords[1]) > 0.78 && Number(rotatedCoords[1]) < 0.81 &&
    Number(rotatedCoords[2]) > 0.19 && Number(rotatedCoords[2]) < 0.24,
    `rotated source phrase must map to displayed coordinates: ${rotatedPhrase}`)
  const counterPhrase = await call('binder_find', { query: 'Counter turned row', pageId: page498 })
  assert.match(counterPhrase, /1 hit\(s\)/)
  const counterCoords = counterPhrase.match(/Counter turned row\s+\[page \S+\s+nx ([\d.]+)\s+ny ([\d.]+)/)
  assert.ok(counterCoords, counterPhrase)
  assert.ok(Number(counterCoords[1]) > 0.20 && Number(counterCoords[1]) < 0.23 &&
    Number(counterCoords[2]) > 0.77 && Number(counterCoords[2]) < 0.82,
    `270° source phrase must map to displayed coordinates: ${counterPhrase}`)

  const samples = []
  for (let i = 0; i < 3; i++) {
    const began = performance.now()
    const result = await call('binder_find', { query: 'Taxable interest', pageId: page500 })
    assert.match(result, /1 hit\(s\)/)
    samples.push(performance.now() - began)
  }
  samples.sort((a, b) => a - b)

  await call('binder_new')
  await call('binder_add_pdfs', { paths: [scanSource] })
  const scanPage = (await call('binder_status')).match(/\bpg_\d+\b/)?.[0]
  assert.ok(scanPage)
  assert.match(await call('binder_find', { query: 'Scanned ledger phrase', pageId: scanPage }), /No hits/)
  const ocrPhrase = await call('binder_find', { query: 'Scanned ledger phrase', pageId: scanPage, ocr: true })
  assert.match(ocrPhrase, /1 hit\(s\)/)
  assert.match(ocrPhrase, /OCR \d+(?:\.\d+)?%/)
  assert.doesNotMatch(ocrPhrase, /\bhitId\b/, 'OCR is not exact evidence for a linked hit ID')
  const ocrAmount = await call('binder_find', { query: '4827.63', pageId: scanPage, ocr: true })
  assert.match(ocrAmount, /1 hit\(s\)/)
  assert.match(ocrAmount, /OCR \d+(?:\.\d+)?%/)
  assert.doesNotMatch(ocrAmount, /\bhitId\b/, 'an OCR amount cannot become a linked source occurrence')
  const ocrCoords = ocrPhrase.match(/scanned ledger phrase\s+\[page \S+\s+nx ([\d.]+)\s+ny ([\d.]+)/i)
  assert.ok(ocrCoords, ocrPhrase)

  // The public hit contains a center. Compare it with the underlying OCR word
  // boxes, then check the exact transformed box center after binder rotation.
  const read = spawnSync(buildPython(), ['-c', `
import json, sys
sys.path.insert(0, sys.argv[2])
from workpaper_engine.text import extract_text
print(json.dumps(extract_text({'cmd':'text','path':sys.argv[1],'pages':[0],'ocr':True})))
`, scanSource, path.resolve(APP, '..', 'engine')], { encoding: 'utf8', env })
  assert.equal(read.status, 0, read.stderr)
  const scanWords = JSON.parse(read.stdout).pages[0].words
  const selected = scanWords.filter((word) => ['scanned', 'ledger', 'phrase'].includes(word.t.toLowerCase()))
  assert.equal(selected.length, 3, JSON.stringify(scanWords))
  assert.deepEqual(selected.map((word) => word.ro), [0, 1, 2])
  assert.equal(new Set(selected.map((word) => word.r)).size, 1)
  assert.ok(selected.every((word) => Number.isFinite(word.conf)), 'OCR confidence survives row grouping')
  const box = [
    Math.min(...selected.map((word) => word.box[0])),
    Math.min(...selected.map((word) => word.box[1])),
    Math.max(...selected.map((word) => word.box[2])),
    Math.max(...selected.map((word) => word.box[3]))
  ]
  assert.ok(Math.abs(Number(ocrCoords[1]) - (box[0] + box[2]) / 2) < 0.01 &&
    Math.abs(Number(ocrCoords[2]) - (box[1] + box[3]) / 2) < 0.01,
    `OCR hit must use the union of the source word boxes: ${ocrPhrase}`)

  await call('binder_rotate_pages', { pageIds: [scanPage], degrees: 90 })
  const turnedPhrase = await call('binder_find', { query: 'Scanned ledger phrase', pageId: scanPage, ocr: true })
  assert.match(turnedPhrase, /1 hit\(s\)/)
  assert.match(turnedPhrase, /OCR \d+(?:\.\d+)?%/)
  assert.doesNotMatch(turnedPhrase, /\bhitId\b/)
  const turnedAmount = await call('binder_find', { query: '4827.63', pageId: scanPage, ocr: true })
  assert.match(turnedAmount, /OCR \d+(?:\.\d+)?%/)
  assert.doesNotMatch(turnedAmount, /\bhitId\b/)
  const turnedCoords = turnedPhrase.match(/scanned ledger phrase\s+\[page \S+\s+nx ([\d.]+)\s+ny ([\d.]+)/i)
  assert.ok(turnedCoords, turnedPhrase)
  const turnedBox = [1 - box[3], box[0], 1 - box[1], box[2]]
  assert.ok(Math.abs(Number(turnedCoords[1]) - (turnedBox[0] + turnedBox[2]) / 2) < 0.01 &&
    Math.abs(Number(turnedCoords[2]) - (turnedBox[1] + turnedBox[3]) / 2) < 0.01,
    `rotated OCR hit must follow the transformed word box: ${turnedPhrase}`)
  console.log(`Passed 500-page MCP inventory, scoped row search, and scanned OCR rotation; median scoped latency ${samples[1].toFixed(1)} ms (target <1000 ms on this Mac).`)
} finally {
  await client.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
