/**
 * Public, headless MCP acceptance for an ordinary native sticky note written to a
 * NEW copy of a rotated, offset-CropBox page that already has a note and a highlight.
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-native-note-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-native-note-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'source.pdf')
const unsafe = path.join(root, 'unsafe.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const output = path.join(root, 'with-note.pdf')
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
c.drawString(80, 650, 'Second visible page'); c.showPage(); c.save()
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
  client = new Client({ name: 'verify-native-note', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json') } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['native_note_info', 'native_note_preview', 'native_note_apply']) {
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
  await denied('native_note_info', { path: outside, pageNumber: 2 }, 'unapproved source')
  const info = await success('native_note_info', { path: source, pageNumber: 2 })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.pageNumber, 2)
  assert.equal(info.page_index, 1)
  assert.equal(info.rotation, 90)
  assert.deepEqual(info.display_size, [600, 450])
  assert.equal(info.note_size, 24)
  await denied('native_note_info', { path: source, pageNumber: 2, sourceSha256: '0'.repeat(64) },
    'stale optional info hash', 'NOTE_SOURCE_CHANGED')
  await denied('native_note_info', { path: unsafe, pageNumber: 2 }, 'an unsafe document',
    'NOTE_UNSUPPORTED_PDF')

  const draft = { nx: 0.25, ny: 0.4, author: 'Review Agent', contents: 'Please tie this to the schedule.' }
  const request = { path: source, pageNumber: 2, sourceSha256: info.source_sha256, ...draft }
  await denied('native_note_preview', { ...request, pageNumber: 3 }, 'out-of-range page', 'NOTE_INVALID_PLACEMENT')
  await denied('native_note_preview', { ...request, nx: 1.2 }, 'coordinate above one')
  await denied('native_note_preview', { ...request, ny: -0.1 }, 'negative coordinate')
  await denied('native_note_preview', { ...request, author: '' }, 'blank author')
  await denied('native_note_preview', { ...request, contents: 'x'.repeat(2001) }, 'overlong contents')
  await denied('native_note_preview', { ...request, contents: 'bad\u0007text' }, 'control characters')
  await denied('native_note_preview', { ...request, sourceSha256: '0'.repeat(64) }, 'stale hash',
    'NOTE_SOURCE_CHANGED')
  const preview = await success('native_note_preview', request)
  assert.equal(preview.source_sha256, info.source_sha256)
  assert.equal(preview.nx, 0.25)
  assert.equal(preview.ny, 0.4)
  assert.equal(preview.center_nx, 0.25)
  assert.equal(preview.center_ny, 0.4)
  assert.equal(preview.clamped, false)
  assert.equal(preview.author, 'Review Agent (AI)')
  assert.equal(preview.attribution, 'agent')
  assert.equal(preview.contents, draft.contents)
  assert.equal(typeof preview.preview_id, 'string')

  const edge = await success('native_note_preview', { ...request, nx: 0, ny: 0 })
  assert.equal(edge.clamped, true)
  assert(Math.abs(edge.center_nx - 12 / 600) < 1e-4 && Math.abs(edge.center_ny - 12 / 450) < 1e-4,
    `edge note was not moved inward: ${edge.center_nx}, ${edge.center_ny}`)
  assert(readFileSync(source).equals(original) && !existsSync(output))

  const apply = { ...request, previewId: preview.preview_id, output }
  await denied('native_note_apply', { ...apply, previewId: '0'.repeat(64) }, 'wrong preview token',
    'NOTE_SOURCE_CHANGED')
  await denied('native_note_apply', { ...apply, contents: 'A different text' }, 'changed contents')
  await denied('native_note_apply', { ...apply, nx: 0.26 }, 'moved placement')
  await denied('native_note_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') },
    'unapproved destination')
  await denied('native_note_apply', { ...apply, output: source }, 'the source as destination')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'existing')
  await denied('native_note_apply', { ...apply, output: occupied }, 'existing destination', 'NOTE_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'existing')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('native_note_apply', apply, 'revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% modified\n')]))
  await denied('native_note_apply', apply, 'changed source', 'NOTE_SOURCE_CHANGED')
  writeFileSync(source, original)
  assert(!existsSync(output), 'a refused note published output')

  const result = await success('native_note_apply', apply)
  assert.equal(result.output_path, realpathSync(output))
  assert(!result.output_path.includes('.ledgerpdf-edit-copy-'), 'public output path was a private stage')
  assert.equal(result.output_sha256, sha(output))
  assert.equal(result.author, 'Review Agent (AI)')
  assert.equal(result.center_nx, 0.25)
  assert.equal(result.center_ny, 0.4)
  assert(readFileSync(source).equals(original), 'source changed during note copy')
  await denied('native_note_apply', apply, 'reused output name', 'NOTE_OUTPUT_EXISTS')

  // The copy: three ordinary annotations, no private payload, page content untouched.
  const inspected = JSON.parse(python(`
import json, pikepdf, sys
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
            'rect': [float(v) for v in annot.Rect]})
    print(json.dumps(rows))
`, [source, output]))
  assert.equal(inspected.length, 3)
  assert.deepEqual(inspected.map((row) => row.contents),
    ['Earlier note', 'Earlier highlight', draft.contents])
  assert(inspected.every((row) => !row.private), 'a private binder payload was written')
  const added = inspected[2]
  assert.equal(added.subtype, '/Text')
  assert.equal(added.author, 'Review Agent (AI)')
  assert(Math.abs((added.rect[2] - added.rect[0]) - 20) < 0.02 && Math.abs((added.rect[3] - added.rect[1]) - 20) < 0.02)
  // For /Rotate 90 the displayed right edge is user up and displayed down is user right:
  // user x = CropBox left + ny * 450, user y = CropBox bottom + nx * 600.
  const cx = (added.rect[0] + added.rect[2]) / 2
  const cy = (added.rect[1] + added.rect[3]) / 2
  assert(Math.abs(cx - (50 + 0.4 * 450)) < 0.05 && Math.abs(cy - (100 + 0.25 * 600)) < 0.05,
    `unexpected user-space center ${cx}, ${cy}`)

  // The write did not touch the open binder; only now is the copy added to one.
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private note stage remained')
  const added2 = await call('binder_add_pdfs', { paths: [output] })
  assert(!added2.error, added2.body)
  const listed = JSON.parse((await call('binder_comments', { limit: 100 })).body)
  const mine = listed.comments.filter((row) => row.contents === draft.contents)
  assert.equal(mine.length, 1, 'binder_comments did not list the new ordinary note')
  assert.equal(mine[0].kind, 'Text')
  assert.equal(mine[0].author, 'Review Agent (AI)')
  assert.equal(mine[0].binderPage, 2)
  assert(listed.count >= 1)
  assert.equal((await call('binder_annotations', {})).body, 'No marks or tapes.',
    'the native note became a LedgerPDF mark')
  console.log('Public native-note MCP: rotated crop geometry, clamp, exclusive output, stale and grant checks, binder_comments discovery OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
