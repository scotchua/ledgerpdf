import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-evidence-'))
const env = { ...process.env, ...isolatedAgentAccess(dir, [dir]).env, WPT_NO_LIVE: '1' }
function python(code) {
  const p = spawnSync(buildPython(), ['-c', code, dir], { cwd: APP, encoding: 'utf8' })
  assert.equal(p.status, 0, p.stderr)
}
async function connect() {
  const c = new Client({ name: 'evidence-regression', version: '1' })
  await c.connect(new StdioClientTransport({ command: process.execPath, args: [path.join(APP, 'out/mcp-server.cjs')], env }))
  return c
}
let client
async function call(name, args = {}, expectError = false) {
  const res = await client.callTool({ name, arguments: args })
  const msg = res.content.map((x) => x.text).join('\n')
  assert.equal(!!res.isError, expectError, name + ': ' + msg)
  return msg
}
try {
  python(`
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
for name, rows in [('summary',[('Reported', '25,250.00')]), ('jan',[('January receipt','12,450.00')]), ('feb',[('Prior-year comparative','8,175.00'),('February receipt','8,175.00')]), ('mar',[('March receipt','4,375.00')])]:
    canvas = Canvas(str(Path(sys.argv[1]) / (name + '.pdf')), pagesize=(612,792))
    if name == 'feb':
        canvas.addPageLabel(0, prefix='Schedule B-2')
    for i,(label, amount) in enumerate(rows):
        canvas.drawString(64,590-i*54,label)
        canvas.drawRightString(475,590-i*54,amount)
    canvas.save()
`)
  client = await connect()
  await call('binder_add_pdfs', { paths: ['summary', 'jan', 'feb', 'mar'].map((n) => path.join(dir, n + '.pdf')) })
  const ids = [...new Set((await call('binder_status')).match(/pg_\d+/g))]
  assert.equal(ids.length, 4)
  const amounts = ['12,450.00', '8,175.00', '4,375.00']
  const sources = []
  for (const [i, amount] of amounts.entries()) {
    const found = (await call('binder_find', { query: amount, pageId: ids[i + 1] })).split('\n').filter((s) => s.includes('hitId'))
    assert.equal(found.length, i === 1 ? 2 : 1)
    const row = i === 1 ? found.find((line) => line.includes('February receipt')) : found[0]
    assert.ok(row)
    sources.push({ pageId: ids[i + 1], hitId: row.match(/hitId (\w+)/)[1], ...(i === 1 ? { context: 'February receipt' } : {}) })
  }
  const req = { pageId: ids[0], amounts, sources, label: 'Receipts', nx: .5, ny: .62, expectedTotal: '25,250.00', requestId: 'receipts' }
  const noLabel = sources.map(({ pageId, hitId }) => ({ pageId, hitId }))
  assert.match(await call('binder_foot', { ...req, sources: noLabel }, true), /repeats/)
  assert.match(await call('binder_foot', { ...req, amounts: ['12,450.01', ...amounts.slice(1)] }, true), /disagrees/)
  assert.match(await call('binder_foot', { ...req, amounts: [amounts[0], amounts[0]], sources: [sources[0], sources[0]] }, true), /counted twice/)
  const concurrent = await Promise.all([call('binder_foot', req), call('binder_foot', req)])
  const created = concurrent.find((reply) => reply.startsWith('DOES NOT FOOT')) ?? ''
  assert.match(created, /DOES NOT FOOT/)
  const tapeId = created.match(/Tape (tp_\d+)/)[1]
  assert.ok(concurrent.some((reply) => reply.includes('Already applied. Tape ' + tapeId)))
  assert.match(await call('binder_foot', req), new RegExp('Already applied.*' + tapeId))
  await call('binder_foot', { ...req, expectedTotal: '25,000.00' }, true)
  const exceptionId = (await call('binder_review_queue')).match(/fx_\d+/)[0]
  await call('binder_set_status', { pageId: ids[0], status: 'reviewed' })
  await call('binder_follow_up_footing_exception', { exceptionId, reason: 'Request February deposit support', by: 'QA' })
  const stampLibrary = path.join(dir, 'receipts.wptstamps.json')
  writeFileSync(stampLibrary, JSON.stringify({ format: 'ledgerpdf-stamp-library', version: 1,
    stamps: ['RC'], meanings: { RC: 'Receipt checked against source' } }))
  await call('binder_import_stamp_library', { file: stampLibrary, apply: true })
  await call('binder_place_mark', { pageId: ids[0], kind: 'text', text: 'RC', nx: .2, ny: .2 })
  await call('binder_rotate_pages', { pageIds: [ids[2]], degrees: 90 })
  const bookmarks = (await call('binder_bookmarks')).split('\n')
  const keys = ['jan', 'feb', 'mar', 'summary'].map(name => {
    const row = bookmarks.find(line => line.trimStart().startsWith(name + ' '))
    const key = row?.match(/\[key (\S+) →/)?.[1]
    assert.ok(key, 'missing source bookmark ' + name)
    return key
  })
  const template = JSON.parse(await call('binder_capture_bookmark_template', { name: 'Receipts then summary', bookmarkKeys: keys }))
  const plan = JSON.parse(await call('binder_preview_repagination', { template }))
  assert.ok(plan.ok)
  assert.deepEqual(plan.preview.targetPageIds, [ids[1], ids[2], ids[3], ids[0]])
  await call('binder_apply_repagination', { previewId: plan.previewId })
  const editable = path.join(dir, 'editable.pdf')
  for (let i = 0; i < 2; i++) {
    await call('binder_save', { path: editable })
    await client.close()
    client = await connect()
    await call('binder_open', { path: editable })
    const queue = await call('binder_review_queue')
    assert.ok(queue.includes(exceptionId) && queue.includes('250.00') && queue.includes('Request February deposit support'), queue)
    const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
    assert.deepEqual([rows.pageId, rows.total, rows.expectedTotal, rows.variance, rows.foots, rows.outstandingExceptionId],
      [ids[0], '25000.00', '25250.00', '-250.00', false, exceptionId])
    assert.deepEqual(rows.rows.map(line => [line.sourcePageId, line.sourceAvailable]),
      ids.slice(1).map(id => [id, true]))
    const inventory = JSON.parse(await call('binder_mark_inventory', { token: 'RC' }))
    assert.deepEqual(inventory.marks.map(mark => [mark.pageId, mark.pageNumber]), [[ids[0], 4]])
    assert.match(await call('binder_legend'), /Receipt checked against source/)
  }
  // Editing February's receipt changes the evidence on just that page.
  // Both copies retain the reviewed summary and the outstanding variance.
  const originalBytesBeforeEdit = readFileSync(editable)
  const list = JSON.parse(await call('edit_copy_targets', { path: editable, pageNumber: 2 })).result
  const receipt = list.targets.find(t => t.text === '8,175.00' && t.row?.includes('February receipt'))
  assert.ok(receipt, 'edit targets distinguish the receipt from the identical comparative')
  const choice = { path: editable, pageNumber: 2, expectedSha256: list.sha256,
    targetId: receipt.id, replacement: '8,275.00' }
  const preview = JSON.parse(await call('edit_copy_preview', choice)).result
  assert.equal(preview.affectedLinks, 1)
  const edited = path.join(dir, 'edited-receipt.pdf')
  await call('edit_copy_apply', { ...choice, previewId: preview.previewId, output: edited })
  assert.deepEqual(readFileSync(editable), originalBytesBeforeEdit)
  assert.match(await call('binder_open', { path: edited }), /source page\(s\) supporting tape figures changed/)
  const review = await call('binder_review_queue')
  assert.ok(review.includes(exceptionId) && review.includes('250.00') && review.includes('Request February deposit support'))
  const editedRows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.deepEqual(editedRows.rows.map(line => line.sourceAvailable), [true, false, true])
  assert.equal(editedRows.variance, '-250.00')
  const resaved = path.join(dir, 'edited-working-save.pdf')
  await call('binder_save', { path: resaved })
  await call('binder_export', { output: path.join(dir, 'edited-for-recipient.pdf'), flatten: true })
  for (const [i, file] of [edited, resaved].entries()) {
    const history = JSON.parse(await call('edit_copy_targets', { path: file, pageNumber: 2 })).result
    assert.equal(history.parentSha256, list.sha256, 'working save retains the source revision of the edit')
    const restored = path.join(dir, `restored-receipt-${i}.pdf`)
    await call('edit_copy_restore', { path: file, originalPath: editable, output: restored, expectedSha256: history.sha256 })
    assert.deepEqual(readFileSync(restored), originalBytesBeforeEdit)
  }
  python(`
import sys, pikepdf, pypdfium2 as pdfium
from pathlib import Path
root = Path(sys.argv[1])
for name in ['edited-receipt.pdf', 'edited-working-save.pdf', 'edited-for-recipient.pdf']:
    with pikepdf.open(root/name) as p:
        assert ('/WPT_EditCopy' in p.Root) == (name != 'edited-for-recipient.pdf')
        assert p.pages[1].label == 'Schedule B-2'
        links = [a for a in p.pages[3].Annots if a.Subtype == pikepdf.Name.Link]
        dests = [list(a.Dest if '/Dest' in a else a.A.D)[0].objgen for a in links]
        assert dests == [p.pages[i].obj.objgen for i in (0, 2)], (name, dests)
    with pdfium.PdfDocument(root/name) as pdf:
        text = pdf[1].get_textpage().get_text_bounded()
        assert text.count('8,175.00') == text.count('8,275.00') == 1
`)
  await call('binder_open', { path: editable })
  assert.deepEqual(JSON.parse(await call('binder_tape_rows', { tapeId })).rows.map(line => line.sourceAvailable), [true, true, true])
  await call('binder_export', { output: path.join(dir, 'recipient.pdf'), flatten: true })
  python(`
import sys, pikepdf, pypdfium2 as pdfium
from pathlib import Path
root = Path(sys.argv[1])
for name in ['editable.pdf', 'recipient.pdf']:
    with pikepdf.open(root/name) as pdf:
        assert pdf.pages[1].label == 'Schedule B-2', 'the February source keeps its native label after repagination'
        links = [a for a in pdf.pages[3].Annots if a.Subtype == pikepdf.Name.Link]
        assert len(links) == 3, (name, len(links))
        for i, a in enumerate(links):
            dest = list(a.Dest if '/Dest' in a else a.A.D)
            assert dest[0].objgen == pdf.pages[i].obj.objgen and str(dest[1]) == '/FitR'
            left, bottom, right, top = map(float, dest[2:])
            assert left < 462 < right and bottom < (540 if i == 1 else 594) < top, (name,i,dest[1:])
            if i == 1: assert not bottom <= 594 <= top, 'landed on comparative row'
        if name == 'recipient.pdf': assert not pdf.attachments
with pdfium.PdfDocument(root/'recipient.pdf') as pdf:
    text_page = pdf[3].get_textpage()
    text = text_page.get_text_bounded()
    assert any('Variance' in row and '-250.00' in row for row in text.splitlines()), text
    assert 'Request February' not in text
    with pikepdf.open(root/'recipient.pdf') as objects:
        links = [a for a in objects.pages[3].Annots if a.Subtype == pikepdf.Name.Link]
        for link, amount in zip(links, ['12,450.00', '8,175.00', '4,375.00'], strict=True):
            assert amount in text_page.get_text_bounded(*map(float, link.Rect)), amount
with pikepdf.open(root/'editable.pdf') as pdf:
    pdf.pages[1].Contents = pdf.make_stream(b'BT /F1 12 Tf 300 536 Td (8,000.00) Tj ET')
    pdf.save(root/'changed.pdf')
`)
  const changed = path.join(dir, 'changed.pdf')
  assert.match(await call('binder_open', { path: changed }), /source page\(s\) supporting tape figures changed/)
  const reopenedQueue = await call('binder_review_queue')
  assert.ok(reopenedQueue.includes(exceptionId) && reopenedQueue.includes('250.00') &&
    reopenedQueue.includes('Request February deposit support'), reopenedQueue)
  for (let save = 1; save <= 2; save++) {
    await call('binder_save', { path: changed })
    await client.close()
    client = await connect()
    await call('binder_open', { path: changed })
    const queue = await call('binder_review_queue')
    assert.ok(queue.includes(exceptionId) && queue.includes('250.00'), queue)
    await call('binder_export', { output: path.join(dir, `changed-recipient-${save}.pdf`), flatten: true })
  }
  python(`
import sys, json, pikepdf, pypdfium2 as pdfium
from pathlib import Path
sys.path.insert(0, str(Path.cwd().parent/'engine'))
from workpaper_engine import session_store
root = Path(sys.argv[1])
for save in (1, 2):
    with pikepdf.open(root/f'changed-recipient-{save}.pdf') as pdf:
        links = [a for a in pdf.pages[3].Annots if a.Subtype == pikepdf.Name.Link]
        assert len(links) == 2, (save, len(links))
        destinations = [list(a.Dest if '/Dest' in a else a.A.D)[0].objgen for a in links]
        assert destinations == [pdf.pages[i].obj.objgen for i in (0, 2)], (save, destinations)
        assert not pdf.attachments
    with pdfium.PdfDocument(root/f'changed-recipient-{save}.pdf') as pdf:
        assert '250.00' in pdf[3].get_textpage().get_text_bounded()
with pikepdf.open(root/'changed.pdf') as pdf:
    envelope = json.loads(bytes(pdf.attachments[session_store.PAYLOAD_NAME].get_file().read_bytes()))
    saved = envelope['session']
    sources = [e['source'] for tape in saved['tapes'] for e in tape['entries'] if 'source' in e]
    assert len(sources) == 3 and any(s['text'] == '8,175.00' for s in sources), sources
    assert len(session_store.read_session(pdf)['changed_evidence_page_ids']) == 0
    session_store.strip_embedded_session(pdf)
    # Even if damage removed every clue that footing evidence existed, the
    # original checksum must prevent an editable open and a subsequent save.
    envelope['session'].pop('footingExceptions', None)
    envelope['session'].pop('tapes', None)
    raw = json.dumps(envelope).encode('utf-8')
    pdf.attachments[session_store.PAYLOAD_NAME] = session_store._new_spec(pdf, raw)
    session_store._append_af(pdf, pdf.Root, pdf.attachments[session_store.PAYLOAD_NAME].obj)
    session_store._append_af(pdf, pdf.pages[0].obj, session_store._new_spec(pdf, raw).obj)
    pdf.save(root/'corrupt.pdf')
with pikepdf.open(root/'changed.pdf') as pdf:
    envelope = json.loads(bytes(pdf.attachments[session_store.PAYLOAD_NAME].get_file().read_bytes()))
    envelope['evidence_text_v1'].pop(envelope['session']['pages'][0]['id'])
    session_store.strip_embedded_session(pdf)
    raw = json.dumps(envelope).encode('utf-8')
    pdf.attachments[session_store.PAYLOAD_NAME] = session_store._new_spec(pdf, raw)
    session_store._append_af(pdf, pdf.Root, pdf.attachments[session_store.PAYLOAD_NAME].obj)
    session_store._append_af(pdf, pdf.pages[0].obj, session_store._new_spec(pdf, raw).obj)
    pdf.save(root/'missing-evidence-hash.pdf')
`)
  const damaged = path.join(dir, 'corrupt.pdf')
  const originalBytes = readFileSync(damaged)
  assert.match(await call('binder_open', { path: damaged }, true), /saved marks inside it are damaged/)
  assert.ok((await call('binder_review_queue')).includes(exceptionId), 'failed open preserves the current binder')
  const recovered = path.join(dir, 'still-open.pdf')
  await call('binder_save', { path: recovered })
  assert.deepEqual(readFileSync(damaged), originalBytes, 'saving the current binder preserves the damaged original')
  await call('binder_open', { path: recovered })
  assert.ok((await call('binder_review_queue')).includes(exceptionId), 'saved binder retains its open exception')
  assert.match(await call('binder_open', { path: path.join(dir, 'missing-evidence-hash.pdf') }), /source page\(s\) supporting tape figures changed/)
  assert.ok((await call('binder_review_queue')).includes(exceptionId))
  await call('binder_export', { output: path.join(dir, 'missing-evidence-recipient.pdf'), flatten: true })
  python(`
import sys, pikepdf
from pathlib import Path
with pikepdf.open(Path(sys.argv[1])/'missing-evidence-recipient.pdf') as pdf:
    links = [a for a in pdf.pages[3].Annots if a.Subtype == pikepdf.Name.Link]
    assert len(links) == 1
    dest = list(links[0].Dest if '/Dest' in links[0] else links[0].A.D)
    assert dest[0].objgen == pdf.pages[2].obj.objgen
`)
  // A file-format upgrade is needed only after its finding loses the page.
  // Reimport the same original to prove even identical pixels cannot reattach it.
  await call('binder_open', { path: editable })
  const sourceBytes = readFileSync(editable)
  assert.match(await call('binder_delete_pages', { pageIds: ids }, true), /Add a replacement page/)
  assert((await call('binder_review_queue')).includes('Request February deposit support'))
  assert.match(await call('binder_delete_pages', { pageIds: [ids[0]] }), /remain open/)
  await call('binder_add_pdfs', { paths: [path.join(dir, 'summary.pdf')] })
  const detached = path.join(dir, 'removed-page-finding.pdf')
  await call('binder_save', { path: detached })
  await client.close()
  client = await connect()
  await call('binder_open', { path: detached })
  const historical = await call('binder_review_queue')
  assert(historical.includes('Source page removed (formerly p.4)') && historical.includes(ids[0]) &&
    historical.includes(exceptionId) && historical.includes('250.00') &&
    historical.includes('Request February deposit support'), historical)
  const cover = await call('binder_summary')
  assert(cover.includes('Source page removed (formerly p.4)') && cover.includes('250.00'), cover)
  assert(!cover.includes('Request February deposit support'), 'private follow-up appeared in the cover')
  await call('binder_follow_up_footing_exception', { exceptionId, reason: 'Waiting for a corrected receipt', by: 'QA' })
  await call('binder_save', { path: detached })
  const publicCover = path.join(dir, 'retained-finding-cover.md')
  await call('binder_add_cover', { path: publicCover })
  const printed = readFileSync(publicCover, 'utf8')
  assert(printed.includes('1 open footing exception requires review in the editable binder.'), printed)
  for (const privateText of ['formerly p.4', '250.00', 'Waiting for a corrected receipt',
    'Request February deposit support', exceptionId]) {
    assert(!printed.includes(privateText), `private finding data appeared on the generated cover: ${privateText}`)
  }
  await call('binder_export', { output: path.join(dir, 'removed-page-recipient.pdf'), flatten: true })
  assert.deepEqual(readFileSync(editable), sourceBytes, 'working on a separate copy changed the original')
  python(`
import json, sys, pikepdf, pypdfium2 as pdfium
from pathlib import Path
sys.path.insert(0, str(Path.cwd().parent/'engine'))
from workpaper_engine import session_store
folder = Path(sys.argv[1])
with pikepdf.open(folder/'removed-page-finding.pdf') as pdf:
    session = json.loads(bytes(pdf.attachments[session_store.PAYLOAD_NAME].get_file().read_bytes()))['session']
    finding, = session['footingExceptions']
    assert session['formatVersion'] == 11 and finding['removedPage']['pageNumber'] == 4
    assert finding['page'] not in {page['id'] for page in session['pages']}
    assert [f['reason'] for f in finding['followUps']] == ['Request February deposit support', 'Waiting for a corrected receipt']
with pikepdf.open(folder/'removed-page-recipient.pdf') as pdf:
    assert not pdf.attachments
with pdfium.PdfDocument(folder/'removed-page-recipient.pdf') as pdf:
    text = '\\n'.join(pdf[i].get_textpage().get_text_bounded() for i in range(len(pdf)))
    assert 'Waiting for a corrected receipt' not in text and 'Request February deposit support' not in text
`)
  console.log('Passed linked footing, changed-source recovery, permanent-copy links, damaged payload rejection and retained $250 finding after page deletion, reimport, follow-up and reopen.')
} finally {
  if (client) await client.close()
  if (process.env.WPT_KEEP_EVIDENCE_FIXTURE === '1') console.log('Synthetic binder directory:', dir)
  else rmSync(dir, { recursive: true, force: true })
}
