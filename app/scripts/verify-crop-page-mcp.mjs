/** Public, headless MCP acceptance for a visible CropBox edit into a new PDF. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync, realpathSync,
  readdirSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { buildSync } from 'esbuild'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-crop-page-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-crop-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'source.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const output = path.join(root, 'cropped.pdf')
const gateEngine = path.join(root, 'delayed-engine.py')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import pikepdf, sys
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 16); c.drawString(80, 700, 'First retained page'); c.showPage()
c.drawString(80, 650, 'Second visible page'); c.showPage(); c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    page = pdf.pages[1]
    page.MediaBox = pikepdf.Array([50, 100, 500, 700])
    page.CropBox = pikepdf.Array([50, 100, 500, 700])
    page.Rotate = 90
    pdf.save(sys.argv[1] + '.prepared')
import os
os.replace(sys.argv[1] + '.prepared', sys.argv[1])
`, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  const original = readFileSync(source)
  if (process.platform !== 'win32') {
    writeFileSync(gateEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
if command.get('cmd') == 'crop_page_apply' and command.get('margins', {}).get('top') == 7:
    sys.stdout.write(json.dumps({'ok': False, 'error': 'CropRefusal: CROP_WRITE_FAILED: synthetic output refusal'}))
    sys.exit(1)
if command.get('cmd') == 'crop_page_apply' and command.get('margins', {}).get('top') == 6:
    root = pathlib.Path(${JSON.stringify(root)})
    (root/'gate-ready').write_text('ready')
    deadline = time.monotonic() + 15
    while not (root/'gate-go').exists():
        if time.monotonic() > deadline: raise TimeoutError('crop gate not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(gateEngine, 0o700)
  }
  client = new Client({ name: 'verify-crop-page', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: gateEngine }) } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['crop_page_info', 'crop_page_preview', 'crop_page_apply']) {
    assert(names.includes(name), `missing ${name}`)
  }
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/before_png|after_png|page_png|base64|Traceback|\.ledgerpdf-edit-copy-/i.test(body),
      `private render or stage leaked through MCP: ${body}`)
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
  const binderBefore = (await call('binder_status', {})).body
  await denied('crop_page_info', { path: outside, pageNumber: 2 }, 'unapproved source')
  const info = await success('crop_page_info', { path: source, pageNumber: 2 })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.pageNumber, 2)
  assert.equal(info.page_index, 1)
  assert.deepEqual(info.media_box, [50, 100, 500, 700])
  assert.deepEqual(info.crop_box, [50, 100, 500, 700])
  assert.deepEqual(info.display_size, [600, 450])
  assert.equal(info.rotation, 90)
  assert.match(info.labelTextTrust, /untrusted PDF metadata/)
  await denied('crop_page_info', { path: source, pageNumber: 2,
    sourceSha256: '0'.repeat(64) }, 'stale optional info hash', 'CROP_SOURCE_CHANGED')
  const margins = { left: 13.5, top: 5, right: 12, bottom: 20 }
  const request = { path: source, pageNumber: 2, sourceSha256: info.source_sha256, margins }
  await denied('crop_page_preview', { ...request, pageNumber: 3 }, 'out-of-range page', 'CROP_INVALID_MARGINS')
  await denied('crop_page_preview', { ...request, sourceSha256: '0'.repeat(64) },
    'stale preview hash', 'CROP_SOURCE_CHANGED')
  await denied('crop_page_preview', { ...request, margins: { ...margins, left: 13.5001 } },
    'overprecision margin')
  await denied('crop_page_preview', { ...request, margins: { left: 0, top: 0, right: 0, bottom: 0 } },
    'zero change')
  await denied('crop_page_preview', { ...request,
    margins: { ...margins, left: 590 } }, 'page collapsed', 'CROP_INVALID_MARGINS')
  const preview = await success('crop_page_preview', request)
  assert.deepEqual(preview.margins, margins)
  assert.deepEqual(preview.new_crop_box, [55, 113.5, 480, 688])
  assert.deepEqual(preview.new_display_size, [574.5, 425])
  assert.equal(typeof preview.preview_id, 'string')
  // Exercise the same result schema directly with malformed native replies.
  const compiled = buildSync({ entryPoints: [path.join(APP, 'src/mcp/crop-page.ts')],
    bundle: true, platform: 'node', format: 'esm', write: false }).outputFiles[0].contents
  const cropBoundary = await import('data:text/javascript;base64,' +
    Buffer.from(compiled).toString('base64'))
  assert(!cropBoundary.cropInfoSchema.safeParse({ ...info, page_count: 1 }).success)
  assert(!cropBoundary.cropInfoSchema.safeParse({ ...info, page_count: 501 }).success)
  assert(!cropBoundary.cropInfoSchema.safeParse({ ...info, label: 'x'.repeat(1025) }).success)
  assert(!cropBoundary.cropPreviewSchema.safeParse({
    ...preview, new_crop_box: [49, 113.5, 480, 688]
  }).success)
  assert(!cropBoundary.cropPreviewSchema.safeParse({
    ...preview, new_crop_box: [55, 113.5, 55, 688]
  }).success)
  assert(!cropBoundary.cropPreviewSchema.safeParse({
    ...preview, new_display_size: [575.5, 425]
  }).success)
  const publicWithImage = cropBoundary.publicCropResult({
    ...preview, before_png: 'iVBORw0KGgoAAAAA', after_png: 'iVBORw0KGgoAAAAA'
  }, 'preview')
  assert(!('before_png' in publicWithImage) && !('after_png' in publicWithImage))
  assert.equal(cropBoundary.safeCropError('CropRefusal: CROP_WRITE_FAILED: hidden detail'),
    'CROP_WRITE_FAILED')
  assert.equal(cropBoundary.safeCropError('requested/CROP_WRITE_FAILED/source.pdf'),
    'CROP_OPERATION_REFUSED')
  assert(readFileSync(source).equals(original) && !existsSync(output))
  const apply = { ...request, previewId: preview.preview_id, output }
  await denied('crop_page_apply', { ...apply, previewId: '0'.repeat(64) },
    'wrong preview token', 'CROP_SOURCE_CHANGED')
  await denied('crop_page_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') },
    'unapproved destination')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'existing')
  await denied('crop_page_apply', { ...apply, output: occupied }, 'existing destination', 'CROP_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'existing')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('crop_page_apply', apply, 'revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% modified\n')]))
  await denied('crop_page_apply', apply, 'changed source', 'CROP_SOURCE_CHANGED')
  writeFileSync(source, original)
  assert(!existsSync(output), 'failed crop published output')
  const result = await success('crop_page_apply', apply)
  assert.equal(result.output_path, realpathSync(output))
  assert(!result.output_path.includes('.ledgerpdf-edit-copy-'),
    'public output path was a private stage')
  assert.equal(result.output_sha256, sha(output))
  assert.deepEqual(result.new_crop_box, preview.new_crop_box)
  assert.deepEqual(result.new_display_size, preview.new_display_size)
  assert(readFileSync(source).equals(original), 'source changed during crop')
  const inspected = spawnSync(PY, ['-c', `
import pikepdf, pypdfium2 as pdfium, sys
with pikepdf.open(sys.argv[1]) as pdf:
    assert len(pdf.pages) == 2
    assert [float(v) for v in pdf.pages[1].CropBox] == [55, 113.5, 480, 688]
with pdfium.PdfDocument(sys.argv[1]) as pdf:
    assert len(pdf) == 2
    assert abs(pdf[1].get_size()[0] - 574.5) < .01
    assert abs(pdf[1].get_size()[1] - 425) < .01
    assert 'First retained page' in pdf[0].get_textpage().get_text_range()
    assert 'Second visible page' in pdf[1].get_textpage().get_text_range()
`, output], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(inspected.status, 0, inspected.stderr)
  await denied('crop_page_apply', apply, 'reused output name', 'CROP_OUTPUT_EXISTS')
  if (process.platform !== 'win32') {
    const writeFailureMargins = { ...margins, top: 7 }
    const writeFailurePreview = await success('crop_page_preview', {
      ...request, margins: writeFailureMargins
    })
    const failedOutput = path.join(root, 'write-refused.pdf')
    await denied('crop_page_apply', {
      ...request, margins: writeFailureMargins,
      previewId: writeFailurePreview.preview_id, output: failedOutput
    }, 'native write failure', 'CROP_WRITE_FAILED')
    assert(!existsSync(failedOutput))
    const laterMargins = { ...margins, top: 6 }
    const laterPreview = await success('crop_page_preview', { ...request, margins: laterMargins })
    const raceOutput = path.join(root, 'revoked-during-run.pdf')
    const pending = call('crop_page_apply', { ...request, margins: laterMargins,
      previewId: laterPreview.preview_id, output: raceOutput })
    for (let n = 0; n < 500 && !existsSync(path.join(root, 'gate-ready')); n++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(path.join(root, 'gate-ready')), 'engine did not reach controlled grant race')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), 'go')
    const revoked = await pending
    assert(revoked.error, `revoked grant published a crop: ${revoked.body}`)
    assert(!existsSync(raceOutput))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  }
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private crop stage remained')
  console.log('Public crop-page MCP: rotated geometry, preview, exclusive output, stale/grant checks OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
