/** Headless public-API regression for a real 500-page synthetic binder. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-pages-'))
const source = path.join(dir, 'five-hundred.pdf')
const scanDir = path.join(dir, 'scans')
mkdirSync(scanDir)
const scanSource = path.join(scanDir, 'scanned-workpaper.pdf')
const mixedSource = path.join(dir, 'mixed-native.pdf')
const denseSource = path.join(dir, 'dense-batch.pdf')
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
mixed = Canvas(sys.argv[3], pagesize=(612, 792))
mixed.drawString(64, 620, 'Native ledger phrase 7,510.25')
mixed.showPage()
mixed.drawString(64, 620, 'This page has no matching phrase')
mixed.showPage()
mixed.drawString(64, 620, 'Native ledger phrase 7,510.25')
mixed.showPage()
mixed.save()
with pikepdf.open(sys.argv[3]) as pdf:
    pdf.pages[2].Rotate = 270
    pdf.save(sys.argv[3] + '.rotated')
os.replace(sys.argv[3] + '.rotated', sys.argv[3])
dense = Canvas(sys.argv[4], pagesize=(612, 792))
dense.setFont('Helvetica', 5)
for page in range(6):
    for line in range(100):
        dense.drawString(10, 760 - line * 7, 'x ' * 41)
    dense.showPage()
dense.setFont('Helvetica', 12)
dense.drawString(64, 620, 'Budget recovery marker')
dense.showPage()
dense.save()
`, source, scanSource, mixedSource, denseSource], { encoding: 'utf8' })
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

  const fullBegan = performance.now()
  const full = await call('binder_find', { query: 'Mirror phrase' })
  const fullMs = performance.now() - fullBegan
  assert.match(full, /1 hit\(s\)/)
  assert.match(full, new RegExp(`Mirror phrase\\s+\\[page ${page500}\\s+nx `))
  const absentBegan = performance.now()
  const absent = await call('binder_find', { query: 'not-on-any-page' })
  const absentMs = performance.now() - absentBegan
  assert.match(absent, /No hits/)
  const absentOneBegan = performance.now()
  assert.match(await call('binder_find', { query: 'not-on-any-page', limit: 1 }), /No hits/)
  const absentOneMs = performance.now() - absentOneBegan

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

  await call('binder_new')
  await call('binder_add_pdfs', { paths: [mixedSource, scanSource] })
  const mixedStatus = await call('binder_status')
  const mixedIds = [...mixedStatus.matchAll(/^\d+\s+(pg_\d+)\s+/gm)].map((match) => match[1])
  assert.equal(mixedIds.length, 4, mixedStatus)
  const [native1, native2, native3, scan] = mixedIds
  await call('binder_move_pages', { pageIds: [scan], beforeIndex: 0 })
  await call('binder_move_pages', { pageIds: [native3], beforeIndex: 1 })
  await call('binder_rotate_pages', { pageIds: [native1], degrees: 90 })
  const binderOrder = [scan, native3, native1, native2]
  const hitLines = (body) => body.split('\n').filter((line) => line.includes('[page '))
  const scopedPhrase = []
  for (const pageId of binderOrder) {
    scopedPhrase.push(...hitLines(await call('binder_find', { query: 'ledger phrase', pageId, ocr: true })))
  }
  const mixedPhrase = await call('binder_find', { query: 'ledger phrase', ocr: true })
  assert.deepEqual(hitLines(mixedPhrase), scopedPhrase,
    'binder-wide multiword hits retain binder order, OCR labels, and rotated coordinates')
  assert.equal(scopedPhrase.length, 3)
  const firstTwo = await call('binder_find', { query: 'ledger phrase', ocr: true, limit: 2 })
  assert.deepEqual(hitLines(firstTwo), scopedPhrase.slice(0, 2), 'hit cap stops in binder order')
  const skippedScan = await call('binder_find', { query: 'ledger phrase' })
  assert.deepEqual(hitLines(skippedScan), scopedPhrase.slice(1))
  assert.match(skippedScan, new RegExp(`have no text layer.*${scan}`))

  const scopedAmounts = []
  for (const pageId of binderOrder) {
    scopedAmounts.push(...hitLines(await call('binder_find', { query: '7,510.25', pageId })))
  }
  const allAmounts = await call('binder_find', { query: '7,510.25' })
  assert.deepEqual(hitLines(allAmounts), scopedAmounts,
    'linked numeric hit IDs, row context and exact positions match scoped calls across rotated sources')
  assert.equal(scopedAmounts.length, 2)
  assert.ok(scopedAmounts.every((line) => /\bhitId [a-f0-9]{64}\s+row Native ledger phrase 7,510\.25/.test(line)))
  const scanAmount = await call('binder_find', { query: '4827.63', ocr: true })
  assert.match(scanAmount, /OCR \d+(?:\.\d+)?%/)
  assert.doesNotMatch(scanAmount, /\bhitId\b/)
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [scanDir] }))
  const early = await call('binder_find', { query: 'ledger phrase', ocr: true, limit: 1 })
  assert.deepEqual(hitLines(early), scopedPhrase.slice(0, 1),
    'an early hit must not require permission for a later source')
  assert.match(await call('binder_find', { query: 'ledger phrase', ocr: true, limit: 2 }, true),
    /outside the approved folders/)
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [dir] }))

  await call('binder_new')
  await call('binder_add_pdfs', { paths: [denseSource] })
  const denseStatus = await call('binder_status')
  const denseLast = denseStatus.match(/^7\s+(pg_\d+)\s+.*p\.7/m)?.[1]
  assert.ok(denseLast, denseStatus)
  const budgetProbe = spawnSync(buildPython(), ['-c', `
import json, sys
sys.path.insert(0, sys.argv[2])
from workpaper_engine.text import extract_text
result = extract_text({'cmd':'text','path':sys.argv[1],'pages':[1,2,3,4,5,6],'ocr':True})
print(json.dumps([{'words':len(p['words']),'truncated':p.get('words_truncated',False),
                   'source':p['source'],'ocr_engine':p.get('ocr_engine')} for p in result['pages']]))
`, denseSource, path.resolve(APP, '..', 'engine')], { encoding: 'utf8', env })
  assert.equal(budgetProbe.status, 0, budgetProbe.stderr)
  const budgetPages = JSON.parse(budgetProbe.stdout)
  assert.equal(budgetPages.slice(0, 5).reduce((sum, page) => sum + page.words, 0), 20_000)
  assert.deepEqual(budgetPages[5], { words: 0, truncated: true, source: 'pdf', ocr_engine: null },
    'budget exhaustion reports unread text for retry and never misclassifies it as OCR')
  const recovered = await call('binder_find', { query: 'Budget recovery marker' })
  assert.match(recovered, new RegExp(`1 hit\\(s\\)[\\s\\S]*page ${denseLast}`),
    'a later page must be retried after the engine batch word budget is exhausted')
  assert.match(recovered, /exceeded the per-page text extraction limit/)
  const recoveredScoped = await call('binder_find', { query: 'Budget recovery marker', pageId: denseLast })
  assert.deepEqual(hitLines(recovered), hitLines(recoveredScoped))
  const recoveredOcr = await call('binder_find', { query: 'Budget recovery marker', ocr: true })
  assert.deepEqual(hitLines(recoveredOcr), hitLines(recoveredScoped))
  assert.doesNotMatch(recoveredOcr, /OCR \d+(?:\.\d+)?%/)
  // Every supported document conversion rejoins the same indexed PDF text path.
  // Exercise the single-page and whole-binder entry points for each file type.
  const inputFiles = ['md', 'markdown', 'csv', 'xlsx', 'xlsm', 'docx'].map(ext => path.join(dir, `fixture.${ext}`))
  const converted = spawnSync(buildPython(), ['-c', `
import sys
from pathlib import Path
from docx import Document
from openpyxl import Workbook
for name in sys.argv[1:]:
    path = Path(name)
    if path.suffix in ('.xlsx', '.xlsm'):
        workbook = Workbook()
        workbook.active['A1'] = 'IndexCheck'
        workbook.save(path)
    elif path.suffix == '.docx':
        document = Document()
        document.add_paragraph('IndexCheck')
        document.save(path)
    else:
        path.write_text('IndexCheck,1\\n', encoding='utf-8')
`, ...inputFiles], { encoding: 'utf8' })
  assert.equal(converted.status, 0, converted.stderr)
  await call('binder_new')
  await call('binder_add_pdfs', { paths: inputFiles })
  const convertedIds = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.equal(convertedIds.length, inputFiles.length)
  const allConverted = hitLines(await call('binder_find', { query: 'IndexCheck' }))
  for (const id of convertedIds) {
    assert.match(await call('binder_read_page', { pageId: id }), /IndexCheck/i)
    const scoped = hitLines(await call('binder_find', { pageId: id, query: 'IndexCheck' }))
    assert.equal(scoped.length, 1)
    assert.ok(allConverted.includes(scoped[0]))
  }

  await call('binder_new')
  await call('binder_add_pdfs', { paths: [mixedSource] })
  const shortened = spawnSync(buildPython(), ['-c', `
import os, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    del pdf.pages[2]
    pdf.save(sys.argv[1] + '.shortened')
os.replace(sys.argv[1] + '.shortened', sys.argv[1])
`, mixedSource], { encoding: 'utf8' })
  assert.equal(shortened.status, 0, shortened.stderr)
  // A file changed since it was added is refused, whether or not the words are still there.
  for (const query of ['matching', 'absent']) {
    assert.match(await call('binder_find', { query, limit: 1 }, true), /changed after it was added to this binder/)
  }

  console.log(`Passed 500-page MCP inventory, scoped row search, and scanned OCR rotation; ` +
    `full-binder last-page ${fullMs.toFixed(1)} ms, no-hit ${absentMs.toFixed(1)} ms, ` +
    `no-hit limit 1 ${absentOneMs.toFixed(1)} ms, ` +
    `median scoped ${samples[1].toFixed(1)} ms (previous binder-wide baseline ~144,000 ms).`)
} finally {
  await client.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
