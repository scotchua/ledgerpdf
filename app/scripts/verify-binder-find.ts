/** Compare the desktop batch service with the public agent on the same source bytes. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { authorizeBinderFindSource, findBinderBatch } from '../src/main/binder-find'
import { runEngine } from '../src/mcp/engine'
import { canAppendFoundFigure, isPrintedAmount, printedFigureCents, printedFigures, verifiedFindFigure } from '../src/renderer/src/printed-figures'
import { samePrintedOccurrence, statedPrintedFigureCents } from '../src/renderer/src/session'
import { verifyBinderFindEdges } from './verify-binder-find-defensive'
// @ts-expect-error The shared test-only JavaScript helper has no declaration file.
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = process.cwd()
const python = process.env.WPT_BUILD_PYTHON ?? path.join(APP, '..', 'engine', '.venv',
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']))
const dir = mkdtempSync(path.join(tmpdir(), 'wpt-human-find-'))
const source = path.join(dir, 'receipts.pdf')
const sha256File = async (file: string) => createHash('sha256').update(readFileSync(file)).digest('hex')
const queries = ['8,175.00', '  February   receipt  ', 'January', 'x-not-present']
const benchmark = process.argv.includes('--benchmark')
const pageCount = benchmark ? 500 : 4
const generated = spawnSync(python, ['-c', `
import io, sys
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
import pypdfium2 as pdfium
from pathlib import Path
from PIL import Image
from workpaper_engine.images import image_to_pdf
from openpyxl import Workbook
from docx import Document
directory = Path(sys.argv[1]).parent
sheet = Workbook()
sheet.active.append(['Schedule', 'Amount'])
sheet.active.append(['February receipt', 8175])
sheet.save(directory/'schedule.xlsx')
memo = Document()
memo.add_paragraph('February receipt 8,175.00')
memo.save(directory/'memo.docx')
c = Canvas(sys.argv[1], pagesize=(612,792))
for i in range(int(sys.argv[2])):
    if i == 0:
        c.drawString(72, 640, 'January deposit 4,200.00')
    elif i == 1:
        for y, label in [(640, 'Prior-year receipt'), (590, 'February receipt')]:
            c.drawString(72, y, label)
            c.drawString(320, y, '8,175.00')
    elif i == 2:
        sample = io.BytesIO()
        original = Canvas(sample, pagesize=(612, 792))
        original.setFont('Helvetica', 24)
        original.drawString(64, 620, 'Scanned ledger amount 4827.63')
        original.save()
        with pdfium.PdfDocument(sample.getvalue()) as doc:
            image = doc[0].render(scale=2).to_pil().convert('RGB')
        c.drawImage(ImageReader(image), 0, 0, 612, 792)
        # Store the pixels sideways and let EXIF restore their intended view.
        photo = Path(sys.argv[1]).with_name('phone-receipt.jpg')
        exif = Image.Exif()
        exif[274] = 6
        image.transpose(Image.Transpose.ROTATE_90).save(photo, quality=92, exif=exif)
        with image_to_pdf(photo) as rendered:
            rendered.save(photo.with_suffix('.pdf'))
    elif i == int(sys.argv[2]) - 1:
        c.drawString(72, 640, 'Annual closing balance')
    else:
        c.drawString(72, 640, f'Workpaper {i+1}')
    c.showPage()
c.save()
`, source, String(pageCount)], { cwd: path.join(APP, '..', 'engine'), encoding: 'utf8' })
assert.equal(generated.status, 0, generated.stderr)

async function agentResults(server: string) {
  const client = new Client({ name: 'desktop-find-parity', version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [server],
    env: { ...process.env, ...isolatedAgentAccess(dir, [dir]).env, WPT_NO_LIVE: '1' } }))
  try {
    async function call(name: string, args: Record<string, unknown> = {}): Promise<string> {
      const response = await client.callTool({ name, arguments: args })
      assert.ok(Array.isArray(response.content))
      const body = response.content.filter(part => part.type === 'text').map(part => part.text).join('\n')
      assert.ok(!response.isError, body)
      return body
    }
    await call('binder_add_pdfs', { paths: [source] })
    const status = await call('binder_status', { startPage: 1, pageCount: Math.min(4, pageCount) })
    const ids = [...new Set(status.match(/\bpg_\d+/g))]
    assert.equal(ids.length, 4)
    await call('binder_rotate_pages', { pageIds: [ids[1]], degrees: 90 })
    const results = []
    for (const query of queries) {
      results.push(await call('binder_find', { query, ...(benchmark ? { pageId: ids[1] } : {}) }))
    }
    await call('binder_rotate_pages', { pageIds: [ids[2]], degrees: 90 })
    const scan = await call('binder_find', { query: 'Scanned ledger', pageId: ids[2], ocr: true })
    await call('binder_new')
    await call('binder_add_pdfs', { paths: [path.join(dir, 'schedule.xlsx'), path.join(dir, 'memo.docx')] })
    const office = await call('binder_find', { query: 'February receipt' })
    assert.match(office, /2 hit\(s\)/)
    return { ids, results, scan, office }
  } finally {
    await client.close()
  }
}

async function main() {
  await verifyBinderFindEdges()
  const capabilities = await runEngine({ cmd: 'text', path: source, pages: [0] })
  assert.ok(capabilities.ok, capabilities.error ?? 'could not read engine capabilities')
  const ocrAvailable = (capabilities.text as { ocr_available?: boolean }).ocr_available
  assert.equal(typeof ocrAvailable, 'boolean', 'engine must report whether local OCR is available')
  const current = await agentResults(path.join(APP, 'out', 'mcp-server.cjs'))
  const baseline = process.env.WPT_VERIFY_BASELINE_MCP
  if (baseline) {
    assert.deepEqual(current, await agentResults(baseline), 'public agent search output and occurrence IDs changed')
    console.log('Pre-feature and current public agent output matched byte for byte.')
  }
  const sha256 = await sha256File(source)
  const canonical = realpathSync(source)
  const admitted = { allowedInputs: new Set([canonical]), openedInputCanonical: new Map<string, string>(),
    agentSessionCanonical: new Map([[source, canonical]]), currentAgentRoots: [realpathSync(dir)] }
  assert.equal(authorizeBinderFindSource(source, admitted), canonical)
  assert.throws(() => authorizeBinderFindSource(path.join(dir, 'other.pdf'), admitted))
  assert.throws(() => authorizeBinderFindSource(source, { ...admitted, currentAgentRoots: [] }))
  assert.throws(() => authorizeBinderFindSource(source, { ...admitted, agentSessionCanonical: new Map() }))
  assert.equal(authorizeBinderFindSource(source, { ...admitted, currentAgentRoots: [], allowedInputs: new Set([source]),
    openedInputCanonical: new Map([[source, canonical]]) }), canonical)
  assert.throws(() => authorizeBinderFindSource(source, { ...admitted,
    openedInputCanonical: new Map([[source, path.join(dir, 'prior-source.pdf')]]) }))
  let reads = 0
  const deps = {
    authorizePath(file: string) {
      assert.equal(file, source, 'file not open in this test binder')
      return file
    },
    sha256File,
    async runEngine(command: Parameters<typeof runEngine>[0]) {
      reads++
      return runEngine(command)
    }
  }
  const pages = current.ids.map((pageId, index) => ({ pageId, index, rotate: index === 1 ? 90 : 0 }))
  const request = { path: source, sha256, pages: benchmark ? pages.slice(1, 2) : pages,
    query: queries[0], ocr: false, limit: 200 }
  for (const [i, query] of queries.entries()) {
    const found = await findBinderBatch({ ...request, query }, deps)
    const rows = current.results[i].split('\n').filter(line => line.includes('  nx '))
    assert.equal(found.hits.length, rows.length, query)
    for (const [j, hit] of found.hits.entries()) {
      const expected = rows[j].match(/^(.*?)\s+\[page (\S+)\s+nx ([\d.]+)\s+ny ([\d.]+)/)
      assert.ok(expected, rows[j])
      assert.equal(hit.text, expected[1].trim())
      assert.equal(hit.pageId, expected[2])
      assert.equal(hit.source, 'native')
      assert.ok(Math.abs((hit.rect[0] + hit.rect[2]) / 2 - Number(expected[3])) < .00003)
      assert.ok(Math.abs((hit.rect[1] + hit.rect[3]) / 2 - Number(expected[4])) < .00003)
      if (query === '8,175.00') assert.match(hit.row, j === 0 ? /prior-year/i : /february/i)
    }
  }
  const first = await findBinderBatch({ ...request, limit: 1 }, deps)
  assert.equal(first.hits.length, 1)
  assert.equal(first.capped, true)
  const more = await findBinderBatch({ ...request, offset: 1, limit: 1 }, deps)
  assert.equal(more.hits.length, 1)
  assert.match(more.hits[0].row, /february/i)
  assert.notDeepEqual(first.hits[0].rect, more.hits[0].rect)
  const wordsReply = await runEngine({ cmd: 'text', path: source, pages: [1], words: true, ocr: false,
    validated_pdf_words: true, expected_sha256: sha256 })
  const nativeWords = (wordsReply.text as { pages: { words: unknown[] }[] }).pages[0].words
  const sourcePage = { id: more.hits[0].pageId, index: 1, rotate: 90, source: 'receipt', w: 792, h: 612 }
  const receiptHit = more.hits[0]
  const figure = verifiedFindFigure(nativeWords, sourcePage, sha256, 1, receiptHit)
  assert.ok(figure && figure.value === 8175 && !figure.negative)
  assert.match(figure.context, /february/i)
  const comparison = verifiedFindFigure(nativeWords, sourcePage, sha256, 1, first.hits[0])
  assert.ok(comparison && !samePrintedOccurrence(comparison.source, figure.source, [sourcePage]))
  assert.ok(samePrintedOccurrence({ ...figure.source, rect: receiptHit.rect }, figure.source, [sourcePage]))
  assert.equal(verifiedFindFigure(nativeWords, sourcePage, sha256, 1, { ...receiptHit, source: 'ocr' }), null)
  assert.equal(verifiedFindFigure([...nativeWords, ...nativeWords], sourcePage, sha256, 1, receiptHit), null,
    'two identical glyph boxes cannot identify one unique source occurrence')
  assert.equal(verifiedFindFigure(nativeWords, sourcePage, sha256, 1, { ...receiptHit, text: '175' }), null)
  assert.equal(isPrintedAmount('8,175.00 net'), false)
  assert.equal(isPrintedAmount('1.234'), false)
  assert.equal(isPrintedAmount('(125.00)'), true)
  assert.equal(Object.is(printedFigureCents('(0.00)'), -0), true)
  assert.equal(printedFigures([{ ...nativeWords[0] as object, t: '(0.00)', rawOccurrenceCount: 1 }],
    sourcePage, sha256, 1)[0]?.negative, true)
  // A figure the engine assembled from separate sign tokens is only ever negative,
  // is found through its bare amount, and never falls back to that amount.
  const signed = { t: '(125.00)', box: [0.2, 0.3, 0.4, 0.32], rawOccurrenceCount: 1,
    amount: { t: '125.00', box: [0.25, 0.3, 0.4, 0.32] } }
  const signedFigure = printedFigures([signed], sourcePage, sha256, 1)[0]
  assert.ok(signedFigure && signedFigure.negative && signedFigure.value === 125 && signedFigure.anchor?.text === '125.00')
  assert.equal(verifiedFindFigure([signed], sourcePage, sha256, 1,
    { text: '125.00', rect: signedFigure.anchor!.rect, source: 'native' })?.source.text, '(125.00)')
  assert.equal(verifiedFindFigure([signed], sourcePage, sha256, 1,
    { text: '125.00', rect: signedFigure.anchor!.rect, source: 'ocr' }), null)
  assert.equal(printedFigures([{ ...signed, t: '125.00' }], sourcePage, sha256, 1).length, 0)
  assert.equal(printedFigures([{ ...signed, amount: { t: '125.00', box: [0.5, 0.3, 0.6, 0.32] } }],
    sourcePage, sha256, 1).length, 0)
  assert.equal(printedFigures([{ ...signed, rawOccurrenceCount: 2 }], sourcePage, sha256, 1).length, 0)
  assert.equal(statedPrintedFigureCents('( 125.00 )'), -12500)
  assert.equal(statedPrintedFigureCents('125.00 -'), -12500)
  assert.equal(Object.is(statedPrintedFigureCents('( 0.00 )'), -0), true)
  for (const invalid of ['125.00 CR', '- 125.00', '( 125.00', '1 25.00', '(  - 125.00 )', '125.00 --'])
    assert.equal(statedPrintedFigureCents(invalid), null, invalid)
  const lines = Array.from({ length: 999 }, () => ({ value: 1, op: '+' as const }))
  assert.equal(canAppendFoundFigure({ entries: lines }), true)
  assert.equal(canAppendFoundFigure({ entries: [...lines, { value: 1, op: '+' }] }), false)
  assert.equal(canAppendFoundFigure({ entries: lines, footing: { expectedCents: 99900, toleranceCents: 0 } }), false)
  for (const invalid of ['(-125)', '125)-', '(125', '--25', '($-10)']) assert.equal(isPrintedAmount(invalid), false)
  const [left, top, right, bottom] = figure.source.rect
  assert.ok(samePrintedOccurrence(figure.source, { ...figure.source, page: 'another-import-of-this-page',
    rect: [1 - bottom, left, 1 - top, right] }, [sourcePage]))
  if (!benchmark) {
    const none = await findBinderBatch({ ...request, query: queries[3] }, deps)
    assert.equal(none.skipped, 1, 'image-only page must be accounted for')
    const scanned = await findBinderBatch({ ...request, pages: pages.map(page =>
      page.index === 2 ? { ...page, rotate: 90 } : page), query: 'Scanned ledger', ocr: true }, deps)
    if (ocrAvailable) {
      assert.equal(scanned.hits.length, 1)
      assert.equal(scanned.hits[0].pageId, pages[2].pageId)
      assert.equal(scanned.hits[0].source, 'ocr')
      assert.match(current.scan, /OCR/)
      assert.doesNotMatch(current.scan, /hitId /)
      const center = current.scan.match(/\bnx ([\d.]+)\s+ny ([\d.]+)/)
      assert.ok(center, current.scan)
      const [x0, y0, x1, y1] = scanned.hits[0].rect
      assert.ok(Math.abs((x0 + x1) / 2 - Number(center[1])) < .00003)
      assert.ok(Math.abs((y0 + y1) / 2 - Number(center[2])) < .00003)
    } else {
      assert.equal(scanned.hits.length, 0)
      assert.equal(scanned.skipped, 1)
      assert.equal(scanned.ocrErrors?.[0]?.pageId, pages[2].pageId)
      assert.match(scanned.ocrErrors[0].error, /no OCR backend/i)
      assert.match(current.scan, /no text layer/i)
    }
  }
  const before = reads
  await assert.rejects(findBinderBatch({ ...request, path: path.join(dir, 'unopened.pdf') }, deps))
  await assert.rejects(findBinderBatch({ ...request, sha256: '0'.repeat(64) }, deps))
  assert.equal(reads, before, 'unapproved file or old fingerprint reached the engine')
  let checks = 0
  await assert.rejects(findBinderBatch(request, { ...deps,
    sha256File: async () => ++checks === 1 ? sha256 : '0'.repeat(64)
  }), 'changed source must invalidate a result before delivery')
  let authorized = true
  await assert.rejects(findBinderBatch(request, { ...deps,
    authorizePath(file) {
      return authorizeBinderFindSource(file, { ...admitted,
        currentAgentRoots: authorized ? admitted.currentAgentRoots : [] })
    },
    async runEngine(command) {
      const result = await runEngine(command)
      authorized = false
      return result
    }
  }), /approval|refused/i)
  for (const [name, content] of [
    ['schedule.md', '# Support schedule\n\nSearchable deposit 475.00\n'],
    ['schedule.csv', 'Description,Amount\nSearchable deposit,475.00\n']
  ]) {
    const file = path.join(dir, name)
    writeFileSync(file, content)
    const found = await findBinderBatch({ ...request, path: file, sha256: await sha256File(file),
      pages: [pages[0]], query: 'Searchable' }, { ...deps, authorizePath(p) { assert.equal(p, file); return p } })
    assert.ok(found.hits.some(hit => hit.source === 'native' && hit.text.includes('Searchable')), name)
  }
  if (!benchmark) {
    const photo = path.join(dir, 'phone-receipt.jpg')
    const exported = path.join(dir, 'phone-receipt.pdf')
    const photoRequest = { ...request, pages: [{ ...pages[0], rotate: 90 }], query: 'Scanned ledger' }
    async function photoFind(file: string, ocr: boolean) {
      const grants = { ...admitted, allowedInputs: new Set([file]), currentAgentRoots: [],
        openedInputCanonical: new Map([[file, realpathSync(file)]]) }
      return findBinderBatch({ ...photoRequest, path: file, sha256: await sha256File(file), ocr },
        { ...deps, authorizePath: p => authorizeBinderFindSource(p, grants) })
    }
    const native = await photoFind(photo, false)
    assert.equal(native.hits.length, 0)
    assert.equal(native.skipped, 1)
    const raw = await photoFind(photo, true)
    const rendered = await photoFind(exported, true)
    assert.deepEqual(raw, rendered, 'the photo and its exported page must give the same OCR result')
    if (ocrAvailable) {
      assert.equal(raw.hits.length, 1, 'rotated phone receipt must be searchable with OCR')
      assert.equal(raw.hits[0].source, 'ocr')
    } else {
      assert.equal(raw.hits.length, 0)
      assert.equal(raw.skipped, 1)
      assert.match(raw.ocrErrors?.[0]?.error ?? '', /no OCR backend/i)
    }
  }
  if (benchmark) {
    const started = performance.now()
    let firstBatchMs = 0
    let matches = 0
    for (let index = 0; index < pageCount;) {
      const count = Math.min(index === 0 ? 1 : 16, pageCount - index)
      const batch = Array.from({ length: count }, (_, n) => ({ pageId: 'pg_' + (index + n + 1), index: index + n, rotate: 0 }))
      const result = await findBinderBatch({ ...request, pages: batch, query: 'Annual closing balance' }, deps)
      if (!index) firstBatchMs = performance.now() - started
      matches += result.hits.length
      index += count
    }
    assert.equal(matches, 1)
    console.log('500-page desktop service search: first batch %d ms, last-page hit %d ms.',
      Math.round(firstBatchMs), Math.round(performance.now() - started))
  }
  assert.equal(await sha256File(source), sha256)
  console.log('Desktop and agent search parity passed, including rotated duplicate amounts and opt-in OCR. Permissions, limits, source changes and unchanged input passed.')
}

main().finally(() => rmSync(dir, { recursive: true, force: true })).catch(error => {
  console.error(error)
  process.exitCode = 1
})
