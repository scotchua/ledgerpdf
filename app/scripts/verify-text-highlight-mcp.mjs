/**
 * Public, headless MCP acceptance for a standard text Highlight written to a NEW copy of a
 * rotated, offset-CropBox page that already has a note and a highlight. Covers duplicate
 * occurrences, a phrase wrapped across a line break (one quadrilateral per line), bounded
 * discovery, stale and unsupported input, exclusive output and the preserved source.
 * Synthetic fixtures only. Needs a built MCP server (`npm run build:mcp`).
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync, realpathSync,
  rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-text-highlight-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-text-highlight-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'source.pdf')
const unsafe = path.join(root, 'unsafe.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const output = path.join(root, 'with-highlight.pdf')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const python = (script, args) => {
  const run = spawnSync(PY, ['-c', script, ...args], {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE }, maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}
let client
try {
  python(`
from reportlab.pdfgen.canvas import Canvas
import os, pikepdf, sys
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 16); c.drawString(80, 700, 'First retained page'); c.showPage()
c.setFont('Helvetica', 14)
for y, line in ((650, 'Total cash on hand'), (630, 'Total payables due'), (610, 'Subtotal and Total reviewed'),
                (560, 'The reviewer must confirm that the'), (540, 'closing balance agrees to the ledger')):
    c.drawString(80, y, line)
c.saveState()
hidden = c.beginText(80, 480); hidden.setTextRenderMode(3); hidden.textOut('Hidden words here'); c.drawText(hidden)
c.restoreState()
c.showPage(); c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    page = pdf.pages[1]
    page.MediaBox = pikepdf.Array([0, 0, 612, 792])
    page.CropBox = pikepdf.Array([50, 100, 500, 700])
    page.Rotate = 90
    note = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Text,
        Rect=pikepdf.Array([100, 300, 124, 324]), Contents=pikepdf.String('Earlier note'),
        T=pikepdf.String('Pat'), F=4, Name=pikepdf.Name.Comment))
    light = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Highlight,
        Rect=pikepdf.Array([200, 400, 300, 416]), QuadPoints=pikepdf.Array([200, 416, 300, 416, 200, 400, 300, 400]),
        C=pikepdf.Array([1, 1, 0]), Contents=pikepdf.String('Earlier highlight'), T=pikepdf.String('Zoe'), F=4))
    page.Annots = pdf.make_indirect(pikepdf.Array([note, light]))
    pdf.save(sys.argv[1] + '.prepared')
os.replace(sys.argv[1] + '.prepared', sys.argv[1])
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String('app.alert(1)'))
    pdf.save(sys.argv[2])
`, [source, unsafe])
  copyFileSync(source, outside)
  const original = readFileSync(source)
  client = new Client({ name: 'verify-text-highlight', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json') } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['text_highlight_find', 'text_highlight_preview', 'text_highlight_apply']) {
    assert(names.includes(name), `missing ${name}`)
  }
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/before_png|after_png|page_png|base64|Traceback|\.ledgerpdf-edit-copy-/i.test(body),
      `private render or stage leaked through MCP: ${body}`)
    assert(!body.includes(root) || name.startsWith('binder_') || /output_path/.test(body),
      `a private path leaked: ${body}`)
    return { error: !!reply.isError, body }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function denied(name, args, why, code) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.body}`)
    if (code) assert(reply.body.includes(code), `${why}: ${reply.body}`)
  }

  await call('binder_new', {})
  const binderBefore = (await call('binder_status', {})).body

  // Discovery: bounded, bound to the source bytes, and able to tell repeated words apart.
  await denied('text_highlight_find', { path: outside, pageNumber: 2, query: 'Total' }, 'unapproved source')
  await denied('text_highlight_find', { path: unsafe, pageNumber: 2, query: 'Total' }, 'an unsafe document',
    'HIGHLIGHT_UNSUPPORTED_PDF')
  await denied('text_highlight_find', { path: source, pageNumber: 2, query: 'Total', sourceSha256: '0'.repeat(64) },
    'stale optional hash', 'HIGHLIGHT_SOURCE_CHANGED')
  await denied('text_highlight_find', { path: source, pageNumber: 3, query: 'Total' }, 'out-of-range page',
    'HIGHLIGHT_INVALID_SELECTION')
  await denied('text_highlight_find', { path: source, pageNumber: 2, query: 'Total', limit: 26 }, 'unbounded limit')
  await denied('text_highlight_find', { path: source, pageNumber: 2, query: '' }, 'empty query')
  await denied('text_highlight_find', { path: source, pageNumber: 2, query: 'x'.repeat(801) }, 'overlong query')
  const found = await success('text_highlight_find', { path: source, pageNumber: 2, query: 'total' })
  assert.equal(found.source_sha256, sha(source))
  assert.equal(found.pageNumber, 2)
  assert.equal(found.rotation, 90)
  assert.deepEqual(found.display_size, [600, 450])
  assert.equal(found.total, 3)
  assert.deepEqual(found.matches.map((m) => m.occurrence), [1, 2, 3])
  assert.equal(new Set(found.matches.map((m) => m.start_word)).size, 3, 'repeated words were not distinguished')
  assert.deepEqual(found.matches.map((m) => m.line), [1, 2, 3])
  assert(found.matches[1].context_after.startsWith('payables due'), found.matches[1].context_after)
  assert(found.matches[2].context_before.endsWith('Subtotal and'), found.matches[2].context_before)
  assert(found.matches.every((m) => m.selectable && m.occurrences === 3 && m.rect.length === 4))
  const paged = await success('text_highlight_find', { path: source, pageNumber: 2, query: 'total', offset: 1, limit: 1 })
  assert.deepEqual(paged.matches.map((m) => m.occurrence), [2])
  assert.equal(paged.truncated, true)

  const hidden = (await success('text_highlight_find', { path: source, pageNumber: 2, query: 'Hidden words here' })).matches[0]
  assert.equal(hidden.selectable, false)
  assert(/hidden/.test(hidden.reason), hidden.reason)

  const wrapped = (await success('text_highlight_find', { path: source, pageNumber: 2, query: 'that the closing balance' })).matches[0]
  assert.equal(wrapped.lines, 2)
  const phrase = await success('text_highlight_find', { path: source, pageNumber: 2, query: 'confirm that the closing balance' })
  assert.equal(phrase.total, 1)
  assert.equal(phrase.matches[0].text, 'confirm that the closing balance')
  assert.equal(phrase.matches[0].end_word - phrase.matches[0].start_word, 4, 'the phrase is not exactly five words')
  assert.equal(phrase.matches[0].lines, 2)
  assert.equal(phrase.matches[0].start_word, wrapped.start_word - 1)
  const base = { path: source, pageNumber: 2, sourceSha256: found.source_sha256 }
  const draft = { startWord: wrapped.start_word, endWord: wrapped.end_word, expectedText: wrapped.text,
    author: 'Review Agent', contents: 'Agrees to the ledger.', color: 'green' }
  const request = { ...base, ...draft }

  // Preview: refuses stale, hidden and malformed input; echoes exactly what was asked.
  await denied('text_highlight_preview', { ...request, expectedText: 'that the closing' }, 'stale text',
    'HIGHLIGHT_STALE_SELECTION')
  await denied('text_highlight_preview', { ...request, startWord: hidden.start_word, endWord: hidden.end_word,
    expectedText: hidden.text }, 'hidden text', 'HIGHLIGHT_UNSUPPORTED_PLACEMENT')
  await denied('text_highlight_preview', { ...request, startWord: 5, endWord: 3 }, 'reversed range')
  await denied('text_highlight_preview', { ...request, endWord: wrapped.start_word + 400 }, 'oversized range')
  await denied('text_highlight_preview', { ...request, color: 'red' }, 'unknown color')
  await denied('text_highlight_preview', { ...request, author: '' }, 'blank author')
  await denied('text_highlight_preview', { ...request, contents: 'bad\u0007text' }, 'control characters')
  await denied('text_highlight_preview', { ...request, sourceSha256: '0'.repeat(64) }, 'stale hash',
    'HIGHLIGHT_SOURCE_CHANGED')
  await denied('text_highlight_preview', { ...request, pageNumber: 3 }, 'out-of-range page',
    'HIGHLIGHT_INVALID_SELECTION')
  const preview = await success('text_highlight_preview', request)
  assert.equal(preview.source_sha256, found.source_sha256)
  assert.equal(preview.text, wrapped.text)
  assert.equal(preview.line_count, 2)
  assert.equal(preview.rects.length, 2)
  assert.equal(preview.author, 'Review Agent (AI)')
  assert.equal(preview.attribution, 'agent')
  assert.equal(preview.color, 'green')
  assert.equal(preview.contents, 'Agrees to the ledger.')
  assert.equal(typeof preview.preview_id, 'string')
  assert(readFileSync(source).equals(original) && !existsSync(output))

  // Apply: bound to the exact preview, source bytes, range, text and attribution.
  const apply = { ...request, previewId: preview.preview_id, output }
  await denied('text_highlight_apply', { ...apply, previewId: '0'.repeat(64) }, 'wrong preview token',
    'HIGHLIGHT_SOURCE_CHANGED')
  await denied('text_highlight_apply', { ...apply, contents: 'A different comment' }, 'changed comment')
  await denied('text_highlight_apply', { ...apply, color: 'blue' }, 'changed color')
  await denied('text_highlight_apply', { ...apply, startWord: wrapped.start_word + 1, expectedText: 'the closing balance' },
    'moved range')
  await denied('text_highlight_apply', { ...apply, expectedText: 'that the closing' }, 'stale text',
    'HIGHLIGHT_STALE_SELECTION')
  await denied('text_highlight_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') }, 'unapproved destination')
  await denied('text_highlight_apply', { ...apply, output: source }, 'the source as destination')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'existing')
  await denied('text_highlight_apply', { ...apply, output: occupied }, 'existing destination', 'HIGHLIGHT_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'existing')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('text_highlight_apply', apply, 'revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% modified\n')]))
  await denied('text_highlight_apply', apply, 'changed source', 'HIGHLIGHT_SOURCE_CHANGED')
  writeFileSync(source, original)
  assert(!existsSync(output), 'a refused highlight published output')

  const result = await success('text_highlight_apply', apply)
  assert.equal(result.output_path, realpathSync(output))
  assert(!result.output_path.includes('.ledgerpdf-edit-copy-'), 'public output path was a private stage')
  assert.equal(result.output_sha256, sha(output))
  assert.equal(result.author, 'Review Agent (AI)')
  assert.equal(result.line_count, 2)
  assert(readFileSync(source).equals(original), 'source changed during highlight copy')
  await denied('text_highlight_apply', apply, 'reused output name', 'HIGHLIGHT_OUTPUT_EXISTS')

  // The copy: a standard Highlight with one quadrilateral per line, earlier annotations untouched.
  const inspected = JSON.parse(python(`
import json, pikepdf, sys
from reportlab.pdfbase.pdfmetrics import stringWidth
with pikepdf.open(sys.argv[1]) as before, pikepdf.open(sys.argv[2]) as after:
    assert len(after.pages) == 2
    for a, b in zip(before.pages, after.pages):
        assert a.Contents.read_bytes() == b.Contents.read_bytes()
    page = after.pages[1]
    assert int(page.Rotate) == 90
    assert [float(v) for v in page.CropBox] == [50, 100, 500, 700]
    rows = []
    for annot in page.Annots:
        rows.append({'subtype': str(annot.Subtype), 'contents': str(annot.get('/Contents', '')),
            'author': str(annot.get('/T', '')), 'private': any(k in annot for k in ('/WPT_Kind', '/WPT_Data')),
            'rect': [float(v) for v in annot.Rect],
            'quads': [float(v) for v in annot.get('/QuadPoints', [])]})
    print(json.dumps({'rows': rows, 'first': 80 + stringWidth('The reviewer must confirm ', 'Helvetica', 14),
                      'second': 80 + stringWidth('closing balance', 'Helvetica', 14)}))
`, [source, output]))
  const rows = inspected.rows
  assert.equal(rows.length, 3)
  assert.deepEqual(rows.map((row) => row.contents), ['Earlier note', 'Earlier highlight', 'Agrees to the ledger.'])
  assert(rows.every((row) => !row.private), 'a private binder payload was written')
  const added = rows[2]
  assert.equal(added.subtype, '/Highlight')
  assert.equal(added.author, 'Review Agent (AI)')
  assert.equal(added.quads.length, 16, 'expected one quadrilateral per line')
  const [first, second] = [added.quads.slice(0, 8), added.quads.slice(8)]
  for (const quad of [first, second]) {
    assert(quad[0] === quad[4] && quad[2] === quad[6] && quad[1] === quad[3] && quad[5] === quad[7], `quad order ${quad}`)
    assert(quad[1] > quad[5] && quad[2] > quad[0] && quad[1] - quad[5] < 20)
  }
  // /Rotate 90 does not turn the text in user space: the lines are still horizontal at y near 560 and 540.
  assert(Math.abs(first[0] - inspected.first) < 1.5 && Math.abs(second[2] - inspected.second) < 1.5,
    `quad x does not follow the printed words: ${first} ${second}`)
  assert(first[5] > second[1] && first[5] > 540 && second[1] < 560, 'the quadrilaterals are not two separate lines')
  assert(Math.abs(first[1] - 560) < 15 && Math.abs(second[1] - 540) < 15)

  // The write did not touch the open binder; only now is the copy added to one.
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private highlight stage remained')
  const added2 = await call('binder_add_pdfs', { paths: [output] })
  assert(!added2.error, added2.body)
  const listed = JSON.parse((await call('binder_comments', { limit: 100 })).body)
  const mine = listed.comments.filter((row) => row.contents === 'Agrees to the ledger.')
  assert.equal(mine.length, 1, 'binder_comments did not list the new standard highlight')
  assert.equal(mine[0].kind, 'Highlight')
  assert.equal(mine[0].author, 'Review Agent (AI)')
  assert.equal(mine[0].binderPage, 2)
  assert.equal(mine[0].quads.length, 2)
  assert(listed.comments.some((row) => row.contents === 'Earlier highlight'), 'a prior highlight was lost')
  assert.equal((await call('binder_annotations', {})).body, 'No marks or tapes.',
    'the standard highlight became a LedgerPDF mark')
  console.log('Public text-highlight MCP: duplicate occurrences, wrapped quads, rotated crop geometry, bounded discovery, stale and grant checks, exclusive output, binder_comments readback OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
