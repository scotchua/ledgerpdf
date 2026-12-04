/**
 * Public stdio MCP and independent PDF checks for binder_recipient_page_preview.
 * Synthetic binders only. Build first: npm run build:mcp
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import {
  copyFileSync, existsSync, lstatSync, mkdtempSync, readdirSync, readFileSync,
  realpathSync, renameSync, rmSync, symlinkSync, unlinkSync, writeFileSync
} from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, REPO, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const ENGINE = path.join(REPO, 'engine')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-recipient-preview-'))
const canonicalRoot = realpathSync(root)
const scratch = mkdtempSync(path.join(os.tmpdir(), 'wpt-recipient-preview-tmp-'))
const work = mkdtempSync(path.join(os.tmpdir(), 'wpt-recipient-preview-work-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'wpt-recipient-preview-outside-'))
const source = path.join(root, 'source.pdf')
const access = isolatedAgentAccess(root, [root])
const MAX_PNG = 2 * 1024 * 1024
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
const META_KEYS = ['binder_page_count', 'height_px', 'index_page_count', 'page', 'page_count',
  'page_kind', 'width_px']
let client

function python(script, args) {
  const run = spawnSync(buildPython(), ['-c', script, ...args], {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE },
    maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}

function fixture(file) {
  python(`
import sys
from reportlab.pdfgen.canvas import Canvas
canvas = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
colors = [(1, 0, 0), (0, 0, 1), (0, .6, 0), (.8, .5, 0)]
for index in range(4):
    canvas.setPageSize((792, 612) if index == 2 else (612, 792))
    canvas.setFillColorRGB(*colors[index])
    canvas.rect(72, 300, 200, 80, fill=1, stroke=0)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.setFont('Helvetica', 16)
    canvas.drawString(72, 420, f'Synthetic schedule {index + 1} control 250.00')
    canvas.showPage()
canvas.save()
`, [file])
}

const bodyOf = reply => (reply.content ?? [])
  .map(part => part.type === 'text' ? part.text : `[${part.type}]`).join('\n')

async function attempt(name, args = {}) {
  try {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, reply, body: bodyOf(reply) }
  } catch (error) {
    return { error: true, reply: null, body: String(error?.message ?? error) }
  }
}

async function ok(name, args = {}) {
  const result = await attempt(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}

function assertPrivate(body, context) {
  for (const secret of [root, canonicalRoot, scratch, work, outside, 'Traceback', '.wpt-working',
    'ledgerpdf-recipient-preview', 'source.pdf', 'source-real.pdf']) {
    assert(!body.includes(secret), `${context} leaked ${secret}: ${body}`)
  }
}

async function refused(args, pattern, context) {
  const result = await attempt('binder_recipient_page_preview', args)
  assert(result.error, `${context} was accepted: ${result.body}`)
  assert(!(result.reply?.content ?? []).some(part => part.type === 'image'), `${context} returned a picture`)
  assertPrivate(result.body, context)
  if (pattern) assert.match(result.body, pattern, context)
  return result.body
}

function pngInfo(data) {
  const bytes = Buffer.from(data, 'base64')
  assert.equal(bytes.toString('base64'), data, 'image data is not straight base64')
  assert(bytes.length > 33 && bytes.length <= MAX_PNG, `PNG is ${bytes.length} bytes`)
  assert(bytes.subarray(0, 8).equals(PNG_SIGNATURE))
  assert.equal(bytes.subarray(12, 16).toString('latin1'), 'IHDR')
  return { bytes, width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20) }
}

/** One successful call, with the whole public shape checked. */
async function shot(args, name) {
  const result = await attempt('binder_recipient_page_preview', args)
  assert(!result.error, `${JSON.stringify(args)}: ${result.body}`)
  const content = result.reply.content
  assert.equal(content.length, 2, 'text then exactly one picture')
  const [textPart, image] = content
  assert.equal(textPart.type, 'text')
  assert.deepEqual(Object.keys(image).sort(), ['data', 'mimeType', 'type'])
  assert.equal(image.type, 'image')
  assert.equal(image.mimeType, 'image/png')
  const value = JSON.parse(textPart.text)
  assert.deepEqual(Object.keys(value).sort(), ['ok', 'result'])
  assert.equal(value.ok, true)
  assert.deepEqual(Object.keys(value.result).sort(), META_KEYS)
  assert(!textPart.text.includes(image.data.slice(0, 48)), 'picture bytes were duplicated in text')
  assertPrivate(textPart.text, 'preview text')
  const png = pngInfo(image.data)
  assert.equal(png.width, value.result.width_px)
  assert.equal(png.height, value.result.height_px)
  assert(Math.max(png.width, png.height) <= (args.maxEdge ?? 1200))
  if (name) writeFileSync(path.join(work, `${name}.png`), png.bytes)
  return { meta: value.result, data: image.data, name }
}

/** The engine's private preview directories still present in the server's TMPDIR. */
const leftovers = () => readdirSync(scratch).filter(name => name.startsWith('ledgerpdf-recipient-preview-'))

function exportPaths(name) {
  return path.join(root, `${name}.pdf`)
}

try {
  fixture(source)
  assert(existsSync(SERVER), 'Build MCP before running this check')
  const connect = async () => {
    const peer = new Client({ name: 'recipient-preview-acceptance', version: '1.0.0' })
    await peer.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
      env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
        TMPDIR: scratch, TEMP: scratch, TMP: scratch } }))
    return peer
  }
  client = await connect()

  const listed = (await client.listTools()).tools.find(tool => tool.name === 'binder_recipient_page_preview')
  assert(listed, 'tool is not registered')
  assert.equal(listed.annotations?.readOnlyHint, true)
  assert.equal(listed.annotations?.openWorldHint, false)
  assert.deepEqual(Object.keys(listed.inputSchema.properties).sort(),
    ['bookmarkIndexPreviewId', 'includeVariance', 'maxEdge', 'pageCounts', 'page'].sort())

  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  const ids = [...new Set((await ok('binder_status')).match(/\bpg_\d+\b/g))]
  assert.equal(ids.length, 4)
  // Two tapes that do not foot: one signed variance each way.
  await ok('binder_foot', { pageId: ids[0], label: 'Under', amounts: ['100.00', '100.00'],
    sources: [], expectedTotal: '250.00', nx: .5, ny: .6 })
  await ok('binder_foot', { pageId: ids[1], label: 'Over', amounts: ['200.00', '100.00'],
    sources: [], expectedTotal: '250.00', nx: .5, ny: .6 })

  const readTools = ['binder_status', 'binder_history', 'binder_review_queue', 'binder_bookmarks',
    'binder_current_page']
  const snapshot = Object.fromEntries(await Promise.all(readTools.map(async name => [name, await ok(name)])))
  const rootBefore = readdirSync(root).sort()

  // Defaults, shape, variance both ways, sizes, and serialized turns.
  const first = await shot({ page: 1 }, 'p1')
  assert.deepEqual({ ...first.meta, width_px: 0, height_px: 0 }, {
    page: 1, page_count: 4, binder_page_count: 4, index_page_count: 0, page_kind: 'binder',
    width_px: 0, height_px: 0
  })
  assert.equal(Math.max(first.meta.width_px, first.meta.height_px), 1200)
  const [second, landscape] = await Promise.all([shot({ page: 2 }, 'p2'), shot({ page: 3 }, 'p3')])
  assert.equal(second.meta.page, 2)
  assert(landscape.meta.width_px > landscape.meta.height_px, 'landscape page is not upright')
  const explicit = await shot({ page: 1, includeVariance: true })
  assert.equal(explicit.data, first.data, 'includeVariance defaults to true')
  const hidden = await shot({ page: 1, includeVariance: false }, 'p1-novariance')
  assert.notEqual(hidden.data, first.data, 'signed variance did not change the picture')
  const hiddenTwo = await shot({ page: 2, includeVariance: false }, 'p2-novariance')
  assert.notEqual(hiddenTwo.data, second.data)
  const small = await shot({ page: 1, maxEdge: 256 }, 'p1-256')
  assert.equal(Math.max(small.meta.width_px, small.meta.height_px), 256)
  const large = await shot({ page: 1, maxEdge: 1600 }, 'p1-1600')
  assert.equal(Math.max(large.meta.width_px, large.meta.height_px), 1600)
  const repeated = await shot({ page: 1 })
  assert.deepEqual([repeated.meta, repeated.data], [first.meta, first.data],
    'a repeated request is not deterministic')

  // Counts and the printable index follow the real export options.
  const plain = JSON.parse(await ok('binder_bookmark_index_preview')).result
  const counted = JSON.parse(await ok('binder_bookmark_index_preview', { pageCounts: true })).result
  assert.notEqual(plain.preview_id, counted.preview_id)
  const total = 4 + counted.index_page_count
  const indexed = await shot({ page: 5, bookmarkIndexPreviewId: counted.preview_id, pageCounts: true }, 'index-counts')
  assert.deepEqual(indexed.meta, { ...indexed.meta, page: 5, page_count: total, binder_page_count: 4,
    index_page_count: counted.index_page_count, page_kind: 'index' })
  const indexedPlain = await shot({ page: 5, bookmarkIndexPreviewId: plain.preview_id }, 'index-plain')
  assert.notEqual(indexedPlain.data, indexed.data, 'pageCounts did not reach the index titles')
  const lastBinder = await shot({ page: 4, bookmarkIndexPreviewId: plain.preview_id }, 'p4-with-index')
  assert.equal(lastBinder.meta.page_kind, 'binder')
  assert.equal(lastBinder.meta.page_count, 4 + plain.index_page_count)

  // Refusals have fixed text, no picture and no private diagnostics.
  await refused({ page: 5 }, /past the end of the outgoing PDF/, 'a page beyond the binder without an index')
  await refused({ page: 5 + plain.index_page_count, bookmarkIndexPreviewId: plain.preview_id },
    /past the end of the outgoing PDF/, 'a page beyond the index')
  await refused({ page: 5, bookmarkIndexPreviewId: counted.preview_id }, /index/i,
    'a token cut with different page-count options')
  await refused({ page: 1, bookmarkIndexPreviewId: 'a'.repeat(64) }, /index/i, 'an unknown index token')
  for (const bad of [{}, { page: 0 }, { page: -1 }, { page: 1.5 }, { page: true }, { page: '1' },
    { page: 5065 }, { page: 1, maxEdge: 255 }, { page: 1, maxEdge: 1601 },
    { page: 1, maxEdge: 1200.5 }, { page: 1, maxEdge: true }, { page: 1, maxEdge: '1200' },
    { page: 1, pageCounts: 'yes' }, { page: 1, includeVariance: 1 },
    { page: 1, bookmarkIndexPreviewId: 'xyz' }]) {
    await refused(bad, undefined, `invalid arguments ${JSON.stringify(bad)}`)
  }

  // A preview is read-only: no state, journal, file or private temporary leftovers.
  for (const [name, before] of Object.entries(snapshot)) {
    assert.equal(await ok(name), before, `preview changed ${name}`)
  }
  assert.deepEqual(readdirSync(root).sort(), rootBefore, 'preview wrote a file beside the sources')
  assert.deepEqual(leftovers(), [], 'engine temporary directory was left behind')

  // True independent agreement: the same options exported by the public tool,
  // then rendered by PDFium separately.
  const refs = {
    variance: exportPaths('ref-variance'), hidden: exportPaths('ref-novariance'),
    counted: exportPaths('ref-index-counts'), plain: exportPaths('ref-index-plain')
  }
  await ok('binder_export', { output: refs.variance, flatten: true })
  await ok('binder_export', { output: refs.hidden, flatten: true, includeVariance: false })
  await ok('binder_export', { output: refs.counted, flatten: true, pageCounts: true,
    bookmarkIndexPreviewId: counted.preview_id })
  await ok('binder_export', { output: refs.plain, flatten: true, bookmarkIndexPreviewId: plain.preview_id })
  const verifier = `
import json, sys
import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageStat
for check in json.load(open(sys.argv[1])):
    with pdfium.PdfDocument(check['pdf']) as document:
        assert len(document) == check['pages'], (check['name'], len(document))
        page = document[check['page'] - 1]
        actual = Image.open(check['png']); actual.load(); actual = actual.convert('RGB')
        reference = page.render(scale=actual.width / page.get_width(), draw_annots=True).to_pil().convert('RGB')
        if reference.size != actual.size:
            reference = reference.resize(actual.size)
        difference = max(ImageStat.Stat(ImageChops.difference(actual, reference)).mean)
        assert difference < 3.0, (check['name'], difference)
        assert actual.getextrema() != ((255, 255), (255, 255), (255, 255)), check['name']
        text = page.get_textpage().get_text_range()
        for needle in check.get('contains', []):
            assert needle in text, (check['name'], needle)
        for needle in check.get('absent', []):
            assert needle not in text, (check['name'], needle)
print('independent render agreement: PASS')
`
  const check = (name, pdf, page, pages, extra = {}) => ({ name, pdf, page, pages,
    png: path.join(work, `${name}.png`), ...extra })
  const checks = [
    check('p1', refs.variance, 1, 4, { contains: ['Variance', '-50.00'] }),
    check('p2', refs.variance, 2, 4, { contains: ['Variance', '+50.00'] }),
    check('p3', refs.variance, 3, 4),
    check('p1-novariance', refs.hidden, 1, 4, { absent: ['Variance', '-50.00'] }),
    check('p2-novariance', refs.hidden, 2, 4, { absent: ['Variance', '+50.00'] }),
    check('p1-256', refs.variance, 1, 4), check('p1-1600', refs.variance, 1, 4),
    check('index-counts', refs.counted, 5, total, { contains: ['Workpaper index'] }),
    check('index-plain', refs.plain, 5, 4 + plain.index_page_count, { contains: ['Workpaper index'] }),
    check('p4-with-index', refs.plain, 4, 4 + plain.index_page_count)
  ]
  const checksFile = path.join(work, 'checks.json')
  writeFileSync(checksFile, JSON.stringify(checks))
  python(verifier, [checksFile])

  // Source alteration, revoked approval, symlink restrictions and live identity.
  const original = readFileSync(source)
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n%altered after import\n')]))
  await refused({ page: 1 }, /changed since it was imported/, 'a source changed after import')
  writeFileSync(source, original)
  await shot({ page: 1 })

  const elsewhere = mkdtempSync(path.join(os.tmpdir(), 'wpt-recipient-preview-other-'))
  try {
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [elsewhere] }))
    await refused({ page: 1 }, /outside the approved folders/, 'a revoked folder approval')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    await refused({ page: 1 }, /no folder has been approved/, 'an empty approval list')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    await shot({ page: 1 })
  } finally {
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(elsewhere, { recursive: true, force: true })
  }

  const real = path.join(root, 'source-real.pdf')
  const escape = path.join(outside, 'copy.pdf')
  copyFileSync(source, escape)
  renameSync(source, real)
  symlinkSync(escape, source)
  try {
    assert(lstatSync(source).isSymbolicLink())
    await refused({ page: 1 }, /outside the approved folders/, 'a source replaced by an outside symlink')
  } finally {
    unlinkSync(source)
    renameSync(real, source)
  }
  await shot({ page: 1 })

  // A reopened saved binder uses its canonical approved working copy.
  const saved = path.join(root, 'saved.pdf')
  await ok('binder_save', { path: saved })
  await client.close()
  client = await connect()
  await ok('binder_open', { path: saved })
  const reopened = await shot({ page: 1 }, 'reopened-p1')
  assert.equal(reopened.meta.page_count, 4)
  await refused({ page: 5 }, /past the end of the outgoing PDF/, 'a reopened binder page beyond the end')
  const reopenedPdf = exportPaths('ref-reopened')
  await ok('binder_export', { output: reopenedPdf, flatten: true })
  const reopenedChecks = path.join(work, 'reopened-checks.json')
  writeFileSync(reopenedChecks, JSON.stringify([check('reopened-p1', reopenedPdf, 1, 4,
    { contains: ['Variance', '-50.00'] })]))
  python(verifier, [reopenedChecks])
  assert.deepEqual(leftovers(), [], 'engine temporary directory was left behind')

  console.log('PASS recipient page preview: read-only MCP, exact image block, defaults, ' +
    'signed variance both ways, index append and counts, bounded PNG, independent PDFium agreement, ' +
    'changed source, revoked approval, symlink refusal, reopened working copy, private errors, temp cleanup')
} finally {
  if (client) await client.close().catch(() => {})
  for (const folder of [root, scratch, work, outside]) {
    if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(folder, { recursive: true, force: true })
  }
  if (process.env.WPT_KEEP_TEST_OUTPUT) console.log(`Evidence retained at ${root}`)
}
