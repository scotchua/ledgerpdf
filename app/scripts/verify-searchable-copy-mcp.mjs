/** Public, headless MCP acceptance for OCR into a new searchable PDF. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:net'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-searchable-copy-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-searchable-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'image-pages.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const fakeInfo = path.join(root, 'fake-info.pdf')
const output = path.join(root, 'searchable.pdf')
const liveEndpoint = path.join(root, 'live-endpoint.json')
const delayedEngine = path.join(root, 'delayed-engine.py')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
let client
try {
  const fixture = [
    'from PIL import Image, ImageDraw, ImageFont',
    'from pathlib import Path',
    'from reportlab.pdfgen.canvas import Canvas',
    'import reportlab, sys, pikepdf',
    'from workpaper_engine.page_labels import write_page_labels',
    'pdf_path = Path(sys.argv[1])',
    "png_path = pdf_path.with_suffix('.png')",
    "image = Image.new('RGB', (1200, 1600), 'white')",
    'draw = ImageDraw.Draw(image)',
    "font = ImageFont.truetype(str(Path(reportlab.__file__).parent/'fonts'/'Vera.ttf'), 84)",
    "draw.text((130, 300), 'BLUE LANTERN 4827', fill='black', font=font)",
    'image.save(png_path)',
    'canvas = Canvas(str(pdf_path), pagesize=(612, 792), invariant=1)',
    'for _ in range(2):',
    '    canvas.drawImage(str(png_path), 0, 0, width=612, height=792)',
    '    canvas.showPage()',
    'canvas.save()',
    'with pikepdf.open(pdf_path) as pdf:',
    "    write_page_labels(pdf, ['scan-A', 'scan-A'])",
    "    pdf.save(str(pdf_path) + '.labeled')",
    "Path(str(pdf_path) + '.labeled').replace(pdf_path)"
  ].join('\n')
  const made = spawnSync(PY, ['-c', fixture, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  copyFileSync(source, fakeInfo)
  const original = readFileSync(source)
  if (process.platform !== 'win32') {
    const wrapper = [
      '#!' + PY,
      'import hashlib, json, pathlib, subprocess, sys, time',
      'command = json.loads(sys.stdin.read())',
      "where = pathlib.Path(command.get('path', ''))",
      'root = pathlib.Path(' + JSON.stringify(root) + ')',
      "if command.get('cmd') == 'searchable_copy_info' and where.name == 'fake-info.pdf':",
      "    result = {'source_sha256': hashlib.sha256(where.read_bytes()).hexdigest(), 'page_count': 501, 'labels': ['bad'] * 501}",
      "    sys.stdout.write(json.dumps({'ok': True, 'result': result})); sys.exit(0)",
      "if command.get('cmd') == 'searchable_copy_preview' and command.get('page_index') == 1:",
      "    result = {'source_sha256': hashlib.sha256(where.read_bytes()).hexdigest(), 'page_count': 2, 'page_index': 1, 'label': 'scan-A', 'backend': 'tesseract', 'words': [{'text':'INJECTED_NOT_PUBLIC','confidence':99,'rect':[.1,.1,.2,.2]}], 'word_count': 2, 'confidence_floor': 40, 'preview_id': 'f' * 64}",
      "    sys.stdout.write(json.dumps({'ok': True, 'result': result})); sys.exit(0)",
      "if command.get('cmd') == 'searchable_copy_apply' and command.get('page_index') == 1:",
      "    result = {'source_sha256': hashlib.sha256(where.read_bytes()).hexdigest(), 'page_count': 2, 'page_index': 1, 'label': 'scan-A', 'backend': 'tesseract', 'word_count': 1, 'confidence_floor': 40, 'preview_id': 'not-the-request', 'output_path': command.get('output_path'), 'output_sha256': 'f' * 64}",
      "    sys.stdout.write(json.dumps({'ok': True, 'result': result})); sys.exit(0)",
      "if command.get('cmd') == 'searchable_copy_preview' and (root / 'arm-preview').exists():",
      "    (root / 'gate-preview.ready').write_text('ready')",
      "    deadline = time.monotonic() + 20",
      "    while not (root / 'gate-preview.go').exists():",
      "        if time.monotonic() > deadline: raise TimeoutError('OCR preview gate not released')",
      "        time.sleep(.02)",
      "if command.get('cmd') == 'searchable_copy_apply':",
      "    for kind in ('revoke', 'live'):",
      "        if (root / ('arm-' + kind)).exists():",
      "            (root / ('gate-' + kind + '.ready')).write_text('ready')",
      "            deadline = time.monotonic() + 20",
      "            while not (root / ('gate-' + kind + '.go')).exists():",
      "                if time.monotonic() > deadline: raise TimeoutError('OCR gate not released')",
      "                time.sleep(.02)",
      '            break',
      'reply = subprocess.run([' + JSON.stringify(PY) + ', *sys.argv[1:]], input=json.dumps(command), text=True, capture_output=True)',
      'sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)'
    ].join('\n')
    writeFileSync(delayedEngine, wrapper)
    chmodSync(delayedEngine, 0o700)
  }
  client = new Client({ name: 'verify-searchable-copy', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: delayedEngine }) } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['searchable_copy_info', 'searchable_copy_preview', 'searchable_copy_apply']) {
    assert(names.includes(name), 'missing ' + name)
  }
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/before_png|after_png|base64|Traceback|\.ledgerpdf-edit-copy-|INJECTED_NOT_PUBLIC/i.test(body),
      'private OCR data or stage leaked: ' + body)
    return { error: !!reply.isError, body }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, name + ': ' + reply.body)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function denied(name, args, why, code) {
    const reply = await call(name, args)
    assert(reply.error, name + ' accepted ' + why + ': ' + reply.body)
    if (code) assert(reply.body.includes(code), why + ': ' + reply.body)
  }
  async function waitFor(marker) {
    for (let i = 0; i < 600 && !existsSync(marker); i++) await pause(20)
    assert(existsSync(marker), 'engine did not reach gate ' + marker)
  }
  const binderBefore = (await call('binder_status', {})).body
  await denied('searchable_copy_info', { path: outside }, 'unapproved PDF')
  if (process.platform !== 'win32') {
    await denied('searchable_copy_info', { path: fakeInfo }, 'over-500 fake page inventory')
  }
  const info = await success('searchable_copy_info', { path: source })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.page_count, 2)
  assert.deepEqual(info.labels, ['scan-A', 'scan-A'])
  assert.match(info.labelTextTrust, /untrusted PDF metadata/)
  const request = { path: source, pageNumber: 1, sourceSha256: info.source_sha256,
    backend: 'tesseract' }
  await denied('searchable_copy_preview', { ...request, sourceSha256: '0'.repeat(64) },
    'stale SHA', 'SEARCHABLE_SOURCE_CHANGED')
  await denied('searchable_copy_preview', { ...request, pageNumber: 3 }, 'out-of-range page')
  if (process.platform !== 'win32') {
    await denied('searchable_copy_preview', { ...request, pageNumber: 2 },
      'fake inconsistent word count')
  }
  const preview = await success('searchable_copy_preview', request)
  assert.equal(preview.source_sha256, info.source_sha256)
  assert.equal(preview.page_index, 0)
  assert.equal(preview.pageNumber, 1)
  assert.equal(preview.backend, 'tesseract')
  assert.equal(preview.word_count, preview.words.length)
  assert(preview.word_count >= 2 && preview.word_count <= 800)
  assert.equal(preview.confidence_floor, 40)
  assert(preview.words.some((word) => /BLUE/i.test(word.text)))
  assert(preview.words.some((word) => /LANTERN/i.test(word.text)))
  assert(preview.words.every((word) => word.confidence >= 0 && word.confidence <= 100 &&
    word.rect[0] < word.rect[2] && word.rect[1] < word.rect[3]))
  assert.match(preview.ocrTextTrust, /estimates/)
  assert(!existsSync(output) && readFileSync(source).equals(original))
  if (process.platform !== 'win32') {
    writeFileSync(path.join(root, 'arm-preview'), 'go')
    const pendingPreview = call('searchable_copy_preview', request)
    await waitFor(path.join(root, 'gate-preview.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-preview.go'), 'go')
    const revokedPreview = await pendingPreview
    assert(revokedPreview.error, 'revoked grant released OCR words: ' + revokedPreview.body)
    assert(!revokedPreview.body.includes('BLUE') && !revokedPreview.body.includes('LANTERN'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(path.join(root, 'arm-preview'))
  }
  const compiled = buildSync({ entryPoints: [path.join(APP, 'src/mcp/searchable-copy.ts')],
    bundle: true, platform: 'node', format: 'esm', write: false }).outputFiles[0].contents
  const boundary = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))
  assert(!boundary.searchableCopyPreviewSchema.safeParse({ ...preview,
    words: [{ text: 'x'.repeat(161), confidence: 80, rect: [0,.1,.2,.3] }],
    word_count: 1 }).success)
  assert(!boundary.searchableCopyPreviewSchema.safeParse({ ...preview,
    words: Array.from({ length: 801 }, () => ({ text: 'x', confidence: 80,
      rect: [.1,.1,.2,.2] })), word_count: 801 }).success)
  assert(!boundary.searchableCopyPreviewSchema.safeParse({ ...preview,
    words: [{ text: 'x', confidence: 80, rect: [.2,.1,.1,.3] }], word_count: 1 }).success)
  assert(!boundary.searchableCopyPreviewSchema.safeParse({ ...preview,
    page_index: 2 }).success)
  const apply = { ...request, previewId: preview.preview_id, output }
  assert(!boundary.searchableCopyPreviewIdSchema.safeParse('wrong').success)
  await denied('searchable_copy_apply', { ...apply, previewId: '0'.repeat(64) },
    'wrong preview token', 'SEARCHABLE_SOURCE_CHANGED')
  await denied('searchable_copy_apply', { ...apply, sourceSha256: '0'.repeat(64) },
    'stale source', 'SEARCHABLE_SOURCE_CHANGED')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'sentinel')
  await denied('searchable_copy_apply', { ...apply, output: occupied },
    'existing output', 'SEARCHABLE_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'sentinel')
  await denied('searchable_copy_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') },
    'unapproved output')
  if (process.platform !== 'win32') {
    await denied('searchable_copy_apply', { ...apply, pageNumber: 2,
      output: path.join(root, 'fake-apply.pdf') }, 'fake wrong preview result',
    'SEARCHABLE_VERIFY_FAILED')
  }
  const result = await success('searchable_copy_apply', apply)
  assert.equal(result.source_sha256, info.source_sha256)
  assert.equal(result.preview_id, preview.preview_id)
  assert.equal(result.backend, preview.backend)
  assert.equal(result.word_count, preview.word_count)
  assert.equal(result.confidence_floor, 40)
  assert.equal(result.output_path, realpathSync(output))
  assert.equal(result.output_sha256, sha(output))
  assert(!result.output_path.includes('.ledgerpdf-edit-copy-'))
  assert(readFileSync(source).equals(original), 'OCR changed the source PDF')
  const inspect = [
    'import pikepdf, pypdfium2 as pdfium, sys',
    'with pikepdf.open(sys.argv[1]) as pdf, pikepdf.open(sys.argv[2]) as source:',
    '    assert len(pdf.pages) == len(source.pages) == 2',
    "    assert source.pages[0].obj.get('/WPT_SearchableCopy') is None",
    "    assert pdf.pages[1].obj.get('/WPT_SearchableCopy') is None",
    "    marker = pdf.pages[0].obj.get('/WPT_SearchableCopy')",
    '    assert marker is not None',
    "    assert str(marker.get('/Backend')) == 'tesseract'",
    "    assert int(marker.get('/WordCount')) >= 2",
    "    assert str(marker.get('/SourceSha256')) == sys.argv[3]",
    "    assert str(marker.get('/PreviewId')) == sys.argv[4]",
    'with pdfium.PdfDocument(sys.argv[1]) as pdf:',
    '    text = pdf[0].get_textpage().get_text_range()',
    "    assert 'BLUE' in text.upper() and 'LANTERN' in text.upper()"
  ].join('\n')
  const inspected = spawnSync(PY, ['-c', inspect, output, source, info.source_sha256,
    preview.preview_id], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(inspected.status, 0, inspected.stderr)
  await denied('searchable_copy_apply', apply, 'reused output name', 'SEARCHABLE_OUTPUT_EXISTS')
  if (process.platform !== 'win32') {
    const revokedOutput = path.join(root, 'revoked-during-run.pdf')
    writeFileSync(path.join(root, 'arm-revoke'), 'go')
    const pending = call('searchable_copy_apply', { ...apply, output: revokedOutput })
    await waitFor(path.join(root, 'gate-revoke.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-revoke.go'), 'go')
    const revoked = await pending
    assert(revoked.error, 'revoked grant published OCR PDF: ' + revoked.body)
    assert(!existsSync(revokedOutput))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(path.join(root, 'arm-revoke'))
    const liveOutput = path.join(root, 'live-during-run.pdf')
    writeFileSync(path.join(root, 'arm-live'), 'go')
    const livePending = call('searchable_copy_apply', { ...apply, output: liveOutput })
    await waitFor(path.join(root, 'gate-live.ready'))
    const socketPath = path.join(root, 'live.sock')
    const liveServer = createServer((socket) => {
      socket.once('data', () => socket.write('{"id":1,"ok":true}\n'))
    })
    try {
      await new Promise((resolve, reject) => {
        liveServer.once('error', reject)
        liveServer.listen(socketPath, resolve)
      })
      writeFileSync(liveEndpoint, JSON.stringify({ socketPath, token: 'synthetic-token' }))
      writeFileSync(path.join(root, 'gate-live.go'), 'go')
      const blocked = await livePending
      assert(blocked.error, 'live access published OCR PDF: ' + blocked.body)
      assert(!existsSync(liveOutput))
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise((resolve) => liveServer.close(resolve))
    }
  }
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [])
  console.log('Public searchable-copy MCP: OCR words, provenance, bounded output, stale and live/grant checks OK')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
