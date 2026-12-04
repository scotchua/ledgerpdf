import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { constants, copyFileSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const fixtureArgs = process.argv.slice(2)
if (fixtureArgs.length && (fixtureArgs.length !== 2 || fixtureArgs[0] !== '--ipad-links-fixture' ||
    !path.isAbsolute(fixtureArgs[1]) || !fixtureArgs[1].toLowerCase().endsWith('.pdf')))
  throw new Error('Use --ipad-links-fixture with an absolute path for a new PDF.')
const dir = mkdtempSync(path.join(tmpdir(), 'wpt-stated-total-'))
const env = { ...process.env, ...isolatedAgentAccess(dir, [dir]).env, WPT_NO_LIVE: '1' }
let client
const runPython = (code, ...args) => {
  const result = spawnSync(buildPython(), ['-c', code, dir, ...args],
    { cwd: APP, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  return result.stdout.trim()
}
async function connect() {
  const peer = new Client({ name: 'stated-total-acceptance', version: '1' })
  await peer.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  return peer
}
async function call(name, args = {}, error = false) {
  const reply = await client.callTool({ name, arguments: args })
  const value = reply.content.map(item => item.text).join('\n')
  assert.equal(!!reply.isError, error, `${name}: ${value}`)
  return value
}
async function occurrence(pageId, query, row) {
  const hits = (await call('binder_find', { pageId, query })).split('\n')
    .filter(line => line.includes('hitId '))
  const chosen = row ? hits.find(line => line.includes(row)) : hits[0]
  assert.ok(chosen, `${query}: ${hits.join('\n')}`)
  return { pageId, hitId: chosen.match(/hitId ([a-f0-9]{64})/)[1],
    ...(row ? { context: row } : {}) }
}
try {
  runPython(`
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
folder = Path(sys.argv[1])
for name in ('stated', 'addends'):
    c = Canvas(str(folder / (name + '.pdf')), pagesize=(612,792), invariant=1)
    c.setFont('Helvetica', 12)
    rows = [('Reported current', '750.00'), ('Prior comparative', '750.00'),
            ('Another printed addend', '750.00')] if name == 'stated' else [
            ('Sales', '600.00'), ('Cash', '400.00'), ('Separate amount', '250.00')]
    for index, (label, amount) in enumerate(rows):
        y = 650 - index * 54
        c.drawString(64, y, label)
        c.drawRightString(470, y, amount)
    c.save()
`)
  client = await connect()
  const input = ['stated', 'addends'].map(name => path.join(dir, name + '.pdf'))
  const original = input.map(file => createHash('sha256').update(readFileSync(file)).digest('hex'))
  await call('binder_add_pdfs', { paths: input })
  const [statedPage, tapePage] = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.ok(statedPage && tapePage)

  // A hit identity binds the page's displayed rotation, not just its amount.
  const stale = await occurrence(statedPage, '750.00', 'Reported current')
  await call('binder_rotate_pages', { pageIds: [statedPage], degrees: 90 })
  const staleRequest = { pageId: tapePage, label: 'Sales', amounts: ['600.00', '400.00'],
    sources: [], expectedTotal: '750.00', statedSource: stale, nx: .53, ny: .65 }
  assert.match(await call('binder_foot', staleRequest, true), /changed|ambiguous|Run binder_find/i)
  const manual = { pageId: tapePage, label: 'Manual control',
    amounts: ['100.00', '100.00'], sources: [], expectedTotal: '200.00',
    nx: .25, ny: .35, requestId: 'manual-control' }
  const manualReply = await call('binder_foot', manual)
  const manualId = manualReply.match(/Tape (tp_\d+)/)[1]
  assert.match(await call('binder_foot', { ...manual, sources: undefined }),
    new RegExp(`Already applied.*${manualId}`))
  const manualRows = JSON.parse(await call('binder_tape_rows', { tapeId: manualId }))
  assert.equal(manualRows.statedTotalSource, 'manual')
  assert.equal(manualRows.statedSourceAvailable, undefined)
  await call('binder_export', { output: path.join(dir, 'manual-only.pdf'), flatten: true })
  runPython(`
import sys, pypdfium2
from pathlib import Path
with pypdfium2.PdfDocument(str(Path(sys.argv[1]) / 'manual-only.pdf')) as pdf:
    text = ' '.join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
    assert 'Stated total' not in text
`)
  const found = (await call('binder_find', { pageId: statedPage, query: '750.00' }))
    .split('\n').filter(line => line.includes('hitId '))
  assert.equal(found.length, 3)
  const chosen = await occurrence(statedPage, '750.00', 'Reported current')
  const addends = [await occurrence(tapePage, '600.00'),
    await occurrence(tapePage, '400.00')]
  const base = { pageId: tapePage, label: 'Sales', amounts: ['600.00', '400.00'],
    sources: addends, expectedTotal: '750.00', nx: .53, ny: .65,
    requestId: 'linked-stated' }
  assert.match(await call('binder_foot', { ...base,
    statedSource: { pageId: statedPage, hitId: chosen.hitId } }, true), /repeats/i)
  assert.match(await call('binder_foot', { ...base, statedSource: chosen,
    expectedTotal: '751.00' }, true), /disagrees/i)
  assert.match(await call('binder_foot', { ...base, statedSource: chosen,
    expectedTotal: '(750.00)' }, true), /disagrees/i)
  assert.match(await call('binder_foot', { ...base, statedSource: chosen,
    sources: [addends[0]] }, true), /each addend/i)
  const reused = { ...base, amounts: ['750.00', '250.00'],
    sources: [chosen, await occurrence(tapePage, '250.00')], statedSource: chosen,
    requestId: 'reused-source' }
  assert.match(await call('binder_foot', reused, true), /reuse|counted twice/i)
  const parallel = await Promise.all([call('binder_foot', { ...base, statedSource: chosen }),
    call('binder_foot', { ...base, statedSource: chosen })])
  const created = parallel.find(reply => reply.startsWith('DOES NOT FOOT'))
  assert.ok(created, parallel.join('\n'))
  const tapeId = created.match(/Tape (tp_\d+)/)[1]
  assert.ok(parallel.some(reply => reply.includes(`Already applied. Tape ${tapeId}.`)))
  assert.match(await call('binder_foot', { ...base, statedSource: chosen }),
    new RegExp(`Already applied.*${tapeId}`))
  assert.match(await call('binder_foot', { ...base, statedSource:
    { ...chosen, context: 'Prior comparative' } }, true), /different footing/i)
  let rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([rows.statedTotalSource, rows.statedSourcePageId,
    rows.statedSourceAvailable, rows.variance, rows.foots],
  ['linked', statedPage, true, '+250.00', false])
  const exceptionId = rows.outstandingExceptionId
  assert.match(exceptionId, /^fx_\d+$/)
  await call('binder_set_status', { pageId: tapePage, status: 'reviewed' })
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))

  const working = path.join(dir, 'working.pdf')
  const recipient = path.join(dir, 'recipient.pdf')
  const hidden = path.join(dir, 'no-variance.pdf')
  await call('binder_save', { path: working })
  await call('binder_export', { output: recipient, flatten: true })
  await call('binder_export', { output: hidden, flatten: true, includeVariance: false })
  runPython(`
import sys
from pathlib import Path
import pikepdf
from pikepdf import Name
import pypdfium2
folder = Path(sys.argv[1]); stated, tape = sys.argv[2:4]
for filename, expect_link in [('working.pdf', True), ('recipient.pdf', True),
                              ('no-variance.pdf', False)]:
    with pikepdf.open(folder / filename) as pdf:
        assert len(pdf.pages) == 2
        # One /FitR from the tape's separately printed stated-total line to
        # its exact selected source page; addend links target the other page.
        tape_page = pdf.pages[1]
        links = [a for a in tape_page.obj.get('/Annots', [])
                 if a.get('/Subtype') == Name.Link and a.get('/Dest')]
        linked = [a for a in links if a.Dest[0] == pdf.pages[0].obj]
        assert len(linked) == int(expect_link), (filename, len(linked))
        if linked:
            assert linked[0].Dest[1] == Name.FitR
            assert len(linked[0].Dest) == 6
            assert all(float(v) == float(v) for v in linked[0].Dest[2:])
            assert float(linked[0].Dest[4]) > float(linked[0].Dest[2])
            assert float(linked[0].Dest[5]) > float(linked[0].Dest[3])
            left, bottom, right, top = map(float, linked[0].Dest[2:])
            assert left < 470 < right and bottom < 650 < top, filename
            assert not bottom < 596 < top, 'link also frames equal comparative figure'
        if filename == 'recipient.pdf':
            assert '/WPT_Session' not in str(pdf.Root)
    if filename != 'working.pdf':
        with pypdfium2.PdfDocument(str(folder / filename)) as rendered:
            text = ' '.join(rendered[i].get_textpage().get_text_range()
                            for i in range(len(rendered)))
            assert ('Stated total' in text) == expect_link, (filename, repr(text[-300:]))
`, statedPage, tapePage)
  assert.deepEqual(input.map(file => createHash('sha256').update(readFileSync(file)).digest('hex')),
    original)

  await client.close()
  client = await connect()
  await call('binder_open', { path: working })
  rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([rows.statedTotalSource, rows.statedSourceAvailable,
    rows.outstandingExceptionId], ['linked', true, exceptionId])
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))
  await call('binder_delete_pages', { pageIds: [statedPage] })
  rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.equal(rows.statedSourceAvailable, false)
  assert.equal(rows.outstandingExceptionId, exceptionId)
  const detached = path.join(dir, 'detached.pdf')
  await call('binder_save', { path: detached })
  await client.close()
  client = await connect()
  await call('binder_open', { path: detached })
  rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual([rows.statedTotalSource, rows.statedSourceAvailable,
    rows.outstandingExceptionId], ['linked', false, exceptionId])
  assert.match(await call('binder_review_queue'), new RegExp(exceptionId))

  // The earlier manual tape is still present with its original source mode.
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId: manualId }))
    .statedTotalSource, 'manual')
  // The iPad reader uses the same recipient PDF that the public agent exported
  // and both independent parsers checked. Never replace an existing fixture.
  if (fixtureArgs.length) copyFileSync(recipient, fixtureArgs[1], constants.COPYFILE_EXCL)
  console.log('stated-total MCP and real PDF acceptance: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
