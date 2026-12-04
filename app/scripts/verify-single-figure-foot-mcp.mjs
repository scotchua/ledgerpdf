import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const folder = mkdtempSync(path.join(tmpdir(), 'wpt-single-foot-'))
const env = { ...process.env, ...isolatedAgentAccess(folder, [folder]).env, WPT_NO_LIVE: '1' }
const source = path.join(folder, 'printed-figures.pdf')
let client
function python(code, ...args) {
  const result = spawnSync(buildPython(), ['-c', code, folder, ...args],
    { cwd: APP, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr || result.stdout)
}
async function connect() {
  const peer = new Client({ name: 'single-figure-foot-acceptance', version: '1' })
  await peer.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  return peer
}
async function call(name, args = {}, error = false) {
  const reply = await client.callTool({ name, arguments: args })
  const body = reply.content.map(item => item.text).join('\n')
  assert.equal(!!reply.isError, error, `${name}: ${body}`)
  return body
}
async function hit(pageId, query, row) {
  const lines = (await call('binder_find', { pageId, query })).split('\n')
    .filter(line => line.includes('hitId '))
  const chosen = row ? lines.find(line => line.includes(row)) : lines[0]
  assert.ok(chosen, `${query}: ${lines.join('\n')}`)
  return { pageId, hitId: chosen.match(/hitId ([a-f0-9]{64})/)[1],
    ...(row ? { context: row } : {}) }
}

try {
  python(`
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
pdf = Path(sys.argv[1]) / 'printed-figures.pdf'
c = Canvas(str(pdf), pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 12)
for y, label, amount in [
    (690, 'Single invoice', '500.00'),
    (630, 'Stated current', '250.00'),
    (570, 'Prior comparative', '250.00'),
    (510, 'Control addend', '750.00'),
    (450, 'Control stated', '750.00'),
    (390, 'Large addend', '50,000,000,000,000.00'),
    (330, 'Large stated', '(50,000,000,000,000.00)')]:
    c.drawString(64, y, label)
    c.drawRightString(470, y, amount)
c.showPage()
c.drawString(64, 690, 'Workpaper area')
c.save()
`)
  const sourceHash = createHash('sha256').update(readFileSync(source)).digest('hex')
  client = await connect()
  await call('binder_add_pdfs', { paths: [source] })
  const [evidencePage, workpaperPage] = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.ok(evidencePage && workpaperPage)
  const invoice = await hit(evidencePage, '500.00')
  const stated = await hit(evidencePage, '250.00', 'Stated current')
  const prior = await hit(evidencePage, '250.00', 'Prior comparative')
  const controlAddend = await hit(evidencePage, '750.00', 'Control addend')
  const controlStated = await hit(evidencePage, '750.00', 'Control stated')
  const largeAddend = await hit(evidencePage, '50,000,000,000,000.00', 'Large addend')
  const largeStated = await hit(evidencePage, '50,000,000,000,000.00', 'Large stated')
  assert.notEqual(stated.hitId, prior.hitId)
  assert.notEqual(controlAddend.hitId, controlStated.hitId)

  const base = { pageId: workpaperPage, label: 'One figure variance',
    amounts: ['500.00'], expectedTotal: '250.00', nx: .55, ny: .30,
    requestId: 'single-variance' }
  const beforeInvalid = await call('binder_status')
  assert.match(await call('binder_foot', { ...base, sources: [] }, true), /one-figure|verified/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice] }, true), /one-figure|stated/i)
  assert.match(await call('binder_foot', { ...base, statedSource: stated }, true), /one-figure|addend/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice], statedSource: stated,
    toleranceCents: 25_000 }, true), /zero tolerance|exact signed difference/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice],
    statedSource: { ...stated, context: 'Prior comparative' } }, true), /repeats|row label/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice],
    statedSource: stated, amounts: ['-500.00'] }, true), /disagrees/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice],
    statedSource: stated, expectedTotal: '-250.00' }, true), /disagrees/i)
  assert.match(await call('binder_foot', { ...base, sources: [invoice],
    statedSource: stated, expectedTotal: '90071992547409.92' }, true), /range|disagrees|figure/i)
  const same = { ...base, label: 'Same source refused', amounts: ['750.00'],
    expectedTotal: '750.00', sources: [controlAddend], statedSource: controlAddend,
    requestId: 'same-source' }
  assert.match(await call('binder_foot', same, true), /reuse|counted twice/i)
  assert.match(await call('binder_foot', { ...base, label: 'Overflow refused',
    amounts: ['50,000,000,000,000.00'], sources: [largeAddend],
    expectedTotal: '(50,000,000,000,000.00)', statedSource: largeStated,
    requestId: 'large-overflow' }, true), /range|whole-cent/i)
  assert.match(await call('binder_foot', { ...base, label: 'Unsafe middle, safe final',
    amounts: ['50,000,000,000,000.00', '50,000,000,000,000.00',
      '(50,000,000,000,000.00)', '(50,000,000,000,000.00)'],
    expectedTotal: '0.00', requestId: 'unsafe-middle' }, true), /range|whole-cent/i)
  assert.match(await call('binder_foot', { ...base, label: 'Non-replayable cent',
    amounts: ['90,071,992,547,400.01', '(90,071,992,547,400.00)'],
    expectedTotal: '0.01', requestId: 'cent-roundtrip' }, true), /represented exactly|whole cents/i)
  assert.equal(await call('binder_status'), beforeInvalid)

  const request = { ...base, sources: [invoice], statedSource: stated }
  const concurrent = await Promise.all([call('binder_foot', request), call('binder_foot', request)])
  const created = concurrent.find(reply => reply.startsWith('DOES NOT FOOT'))
  assert.ok(created, concurrent.join('\n'))
  const tapeId = created.match(/Tape (tp_\d+)/)[1]
  assert.ok(concurrent.some(reply => reply.includes(`Already applied. Tape ${tapeId}.`)))
  assert.match(await call('binder_foot', request), new RegExp(`Already applied.*${tapeId}`))
  const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([rows.statedTotalSource, rows.statedSourcePageId,
    rows.statedSourceAvailable, rows.variance, rows.foots],
  ['linked', evidencePage, true, '+250.00', false])
  const exceptionId = rows.outstandingExceptionId
  assert.match(exceptionId, /^fx_\d+$/)
  await call('binder_set_status', { pageId: workpaperPage, status: 'reviewed' })
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))

  const equal = { pageId: workpaperPage, label: 'One figure equal',
    amounts: ['750.00'], sources: [controlAddend], expectedTotal: '750.00',
    statedSource: controlStated, nx: .55, ny: .70, requestId: 'single-equal' }
  const footed = await call('binder_foot', equal)
  assert.match(footed, /^FOOTS/)
  const footedId = footed.match(/Tape (tp_\d+)/)[1]
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId: footedId })).foots, true)
  const legacy = { pageId: workpaperPage, label: 'Legacy manual two',
    amounts: ['10.00', '20.00'], sources: [], expectedTotal: '30.00',
    nx: .20, ny: .78, requestId: 'manual-two' }
  assert.match(await call('binder_foot', legacy), /^FOOTS/)
  const tolerated = await call('binder_foot', { ...legacy, label: 'Legacy tolerance',
    expectedTotal: '30.01', toleranceCents: 1, nx: .8, ny: .85,
    requestId: 'manual-tolerance' })
  assert.match(tolerated, /^FOOTS/)
  const toleranceTape = tolerated.match(/Tape (tp_\d+)/)[1]
  const toleranceRows = JSON.parse(await call('binder_tape_rows', { tapeId: toleranceTape }))
  assert.deepEqual([toleranceRows.tolerance, toleranceRows.variance, toleranceRows.foots],
    ['0.01', '-0.01', true])

  const working = path.join(folder, 'working.pdf')
  const recipient = path.join(folder, 'recipient.pdf')
  const noVariance = path.join(folder, 'no-variance.pdf')
  await call('binder_save', { path: working })
  await call('binder_export', { output: recipient, flatten: true })
  await call('binder_export', { output: noVariance, flatten: true, includeVariance: false })
  python(`
import sys
from pathlib import Path
import pikepdf
from pikepdf import Name
import pypdfium2
folder = Path(sys.argv[1])
for name, expect_stated in [('working.pdf', True), ('recipient.pdf', True),
                            ('no-variance.pdf', False)]:
    with pikepdf.open(folder / name) as pdf:
        assert len(pdf.pages) == 2 and pdf.check_pdf_syntax() == []
        links = [a for a in pdf.pages[1].obj.get('/Annots', [])
                 if a.get('/Subtype') == Name.Link and a.get('/Dest')
                 and a.Dest[0] == pdf.pages[0].obj]
        assert len(links) == (4 if expect_stated else 2), (name, len(links))
        target_centers = []
        row_centers = []
        for link in links:
            assert link.Dest[1] == Name.FitR and len(link.Dest) == 6
            left, bottom, right, top = map(float, link.Dest[2:])
            assert left < 470 < right and right > left and top > bottom
            target_centers.append((bottom + top) / 2)
            rect = [float(x) for x in link.Rect]
            assert rect[2] > rect[0] and rect[3] > rect[1]
            row_centers.append((rect[1] + rect[3]) / 2)
        expected_rows = [690, 510] + ([630, 450] if expect_stated else [])
        assert all(any(abs(center - y) < 30 for y in expected_rows)
                   for center in target_centers), (name, target_centers)
        assert len({round(y, 1) for y in row_centers}) == len(links), (name, row_centers)
        if name == 'recipient.pdf':
            assert '/WPT_Session' not in str(pdf.Root)
    if name != 'working.pdf':
        with pypdfium2.PdfDocument(str(folder / name)) as rendered:
            text = ' '.join(rendered[i].get_textpage().get_text_range()
                            for i in range(len(rendered)))
            assert ('Stated total' in text) == expect_stated, (name, text[-350:])
`)
  assert.equal(createHash('sha256').update(readFileSync(source)).digest('hex'), sourceHash)

  await client.close()
  client = await connect()
  await call('binder_open', { path: working })
  const reopened = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([reopened.statedTotalSource, reopened.statedSourceAvailable,
    reopened.outstandingExceptionId], ['linked', true, exceptionId])
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))
  await call('binder_delete_pages', { pageIds: [evidencePage] })
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId })).statedSourceAvailable, false)
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))
  const detached = path.join(folder, 'detached.pdf')
  await call('binder_save', { path: detached })
  await client.close()
  client = await connect()
  await call('binder_open', { path: detached })
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId })).outstandingExceptionId,
    exceptionId)
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))
  console.log('single-figure footing MCP and real PDF acceptance: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(folder, { recursive: true, force: true })
}
