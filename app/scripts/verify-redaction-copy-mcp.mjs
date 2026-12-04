/** Public stdio acceptance for a one-rectangle, all-page image-only copy. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, rmSync, truncateSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-redaction-copy-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-redaction-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'source.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const fake = path.join(root, 'fake-preview.pdf')
const working = path.join(root, 'working.pdf')
const output = path.join(root, 'masked.pdf')
const liveEndpoint = path.join(root, 'live-endpoint.json')
const delayedEngine = path.join(root, 'delayed-engine.py')
const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex')
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
let client
try {
  const fixture = [
    'import pikepdf, sys',
    'from pathlib import Path',
    'from reportlab.pdfgen.canvas import Canvas',
    'from workpaper_engine.page_labels import write_page_labels',
    'out = Path(sys.argv[1])',
    'c = Canvas(str(out), pagesize=(612,792), invariant=1)',
    "c.setFont('Helvetica', 16)",
    "c.drawString(100,600,'SYNTHETIC PRIVATE 4827')",
    'c.setFillColorRGB(1,0,0); c.rect(400,100,45,45,fill=1,stroke=0)',
    'c.showPage()',
    "c.drawString(100,600,'CONTROL SECOND PAGE')",
    'c.showPage(); c.save()',
    'with pikepdf.open(out) as pdf:',
    "    write_page_labels(pdf, ['scan-A','scan-A'])",
    "    pdf.save(str(out)+'.labeled')",
    "Path(str(out)+'.labeled').replace(out)"
  ].join('\n')
  const made = spawnSync(PY, ['-c', fixture, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  copyFileSync(source, fake)
  const marked = spawnSync(PY, ['-c', [
    'import pikepdf, sys',
    'with pikepdf.open(sys.argv[1]) as pdf:',
    "    pdf.pages[0].obj.WPT_PrivateFixture = pikepdf.String('synthetic')",
    '    pdf.save(sys.argv[2])'
  ].join('\n'), source, working], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(marked.status, 0, marked.stderr)
  const original = readFileSync(source)
  if (process.platform !== 'win32') {
    const wrapper = [
      '#!' + PY,
      'import hashlib, json, pathlib, subprocess, sys, time',
      'command = json.loads(sys.stdin.read())',
      "where = pathlib.Path(command.get('path', ''))",
      'root = pathlib.Path(' + JSON.stringify(root) + ')',
      "if command.get('cmd') == 'redaction_copy_preview' and where.name == 'fake-preview.pdf':",
      "    rect = command['rect']",
      "    result = {'source_sha256': hashlib.sha256(where.read_bytes()).hexdigest(), 'page_count':2,'page_index':0,'label':'scan-A','rect':rect,'mask_pixels':[1,1,2,2],'width_pixels':1224,'height_pixels':1584,'raster_dpi':144,'preview_id':'f'*64,'before_png':'iVBORw0KGgoAAA=','secret_path':'/private/client'}",
      "    sys.stdout.write(json.dumps({'ok':True,'result':result})); sys.exit(0)",
      "if command.get('cmd') in ('redaction_copy_preview','redaction_copy_apply'):",
      "    for kind in ('preview','revoke','live'):",
      "        if (root / ('arm-'+kind)).exists():",
      "            (root / ('gate-'+kind+'.ready')).write_text('ready')",
      "            deadline = time.monotonic()+30",
      "            while not (root / ('gate-'+kind+'.go')).exists():",
      "                if time.monotonic()>deadline: raise TimeoutError('gate not released')",
      '                time.sleep(.02)',
      '            break',
      'reply = subprocess.run([' + JSON.stringify(PY) + ', *sys.argv[1:]], input=json.dumps(command), text=True, capture_output=True)',
      'sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)'
    ].join('\n')
    writeFileSync(delayedEngine, wrapper)
    chmodSync(delayedEngine, 0o700)
  }
  client = new Client({ name: 'verify-redaction-copy', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: delayedEngine }) } }))
  const tools = (await client.listTools()).tools
  for (const name of ['redaction_copy_info', 'redaction_copy_preview', 'redaction_copy_apply']) {
    assert(tools.some(tool => tool.name === name), 'missing ' + name)
  }
  const applyDocs = tools.find(tool => tool.name === 'redaction_copy_apply').description
  assert.match(applyDocs, /EVERY output page is image-only/)
  assert.match(applyDocs, /not human approval/)
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map(part => part.text ?? '').join('\n')
    assert(!/before_png|after_png|base64|Traceback|secret_path|\/private\/client|\.ledgerpdf-edit-copy-/i.test(body),
      'private image, path or stage leaked: ' + body)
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
    for (let i = 0; i < 1_500 && !existsSync(marker); i++) await pause(20)
    assert(existsSync(marker), 'engine did not reach gate ' + marker)
  }
  const binderBefore = (await call('binder_status', {})).body
  await denied('redaction_copy_info', { path: outside }, 'unapproved source')
  await denied('redaction_copy_info', { path: working },
    'working/private PDF', 'REDACTION_UNSUPPORTED_PDF')
  const oversized = path.join(root, 'too-large.pdf')
  writeFileSync(oversized, 'x')
  truncateSync(oversized, 128 * 1024 * 1024 + 1)
  await denied('redaction_copy_info', { path: oversized }, 'oversized source', 'REDACTION_UNSUPPORTED_PDF')
  const info = await success('redaction_copy_info', { path: source })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.page_count, 2)
  assert.deepEqual(info.labels, ['scan-A', 'scan-A'])
  assert.equal(info.raster_dpi, 144)
  assert.equal(info.page_index, undefined)
  const pageInfo = await success('redaction_copy_info', { path: source,
    sourceSha256: info.source_sha256, pageNumber: 1 })
  assert.equal(pageInfo.page_index, 0)
  assert.equal(pageInfo.width_pixels, 1224)
  assert.equal(pageInfo.height_pixels, 1584)
  assert.equal(pageInfo.label, 'scan-A')
  await denied('redaction_copy_info', { path: source, pageNumber: 1 },
    'unbound page read', 'REDACTION_OPERATION_REFUSED')
  await denied('redaction_copy_info', { path: source, sourceSha256: '0'.repeat(64),
    pageNumber: 1 }, 'stale page info', 'REDACTION_SOURCE_CHANGED')
  const rect = [.12, .20, .62, .31]
  const request = { path: source, sourceSha256: info.source_sha256,
    pageNumber: 1, rect }
  await denied('redaction_copy_preview', { ...request, rect: [.5,.2,.2,.3] },
    'reversed rectangle')
  await denied('redaction_copy_preview', { ...request, pageNumber: 3 },
    'nonexistent page', 'REDACTION_INVALID_RECT')
  await denied('redaction_copy_preview', { ...request, sourceSha256: '0'.repeat(64) },
    'stale source', 'REDACTION_SOURCE_CHANGED')
  if (process.platform !== 'win32') {
    await denied('redaction_copy_preview', { ...request, path: fake },
      'inconsistent native pixel mask', 'REDACTION_VERIFY_FAILED')
  }
  const preview = await success('redaction_copy_preview', request)
  assert.equal(preview.page_index, 0)
  assert.equal(preview.pageNumber, 1)
  assert.deepEqual(preview.rect, rect)
  assert.equal(preview.raster_dpi, 144)
  assert.deepEqual(preview.mask_pixels, [146,316,759,492])
  assert.match(preview.preview_id, /^[a-f0-9]{64}$/)
  assert.match(preview.copyScope, /every output page is image-only/i)
  assert.equal((await success('redaction_copy_preview', request)).preview_id,
    preview.preview_id, 'the same complete source must give the same preview token')
  assert(readFileSync(source).equals(original))
  assert(!existsSync(output))
  if (process.platform !== 'win32') {
    writeFileSync(path.join(root, 'arm-preview'), 'go')
    const pending = call('redaction_copy_preview', request)
    await waitFor(path.join(root, 'gate-preview.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-preview.go'), 'go')
    const revoked = await pending
    assert(revoked.error && !revoked.body.includes('mask_pixels'),
      'revoked grant released preview geometry: ' + revoked.body)
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(path.join(root, 'arm-preview'))
  }
  const boundary = await import('data:text/javascript;base64,' + Buffer.from(buildSync({
    entryPoints: [path.join(APP, 'src/mcp/redaction-copy.ts')], bundle: true,
    platform: 'node', format: 'esm', write: false
  }).outputFiles[0].contents).toString('base64'))
  assert(!boundary.redactionCopyRectSchema.safeParse([0,.1,1.1,.2]).success)
  assert(!boundary.redactionCopyPreviewSchema.safeParse({ ...preview,
    mask_pixels: [1,1,2,2] }).success)
  assert(!boundary.redactionCopyPreviewSchema.safeParse({ ...preview,
    mask_pixels: [preview.mask_pixels[0] + 1, ...preview.mask_pixels.slice(1)] }).success,
    'a one-pixel inward mask must not be accepted')
  const areas = [{pageNumber: 2, rect}, {pageNumber: 1, rect: [.1,.24,.62,.32]},
    {pageNumber: 1, rect: [.12,.21,.61,.31]}]
  const batchRequest = { path: source, sourceSha256: info.source_sha256, areas }
  const pageOne = await success('redaction_batch_preview', { ...batchRequest, pageNumber: 1 })
  const pageTwo = await success('redaction_batch_preview', { ...batchRequest, pageNumber: 2 })
  assert.equal(pageOne.batchId, pageTwo.batchId)
  assert.notEqual(pageOne.pagePreviewId, pageTwo.pagePreviewId)
  assert.deepEqual(pageOne.areas.map(area => area.pageNumber), [2, 1, 1])
  assert.deepEqual(pageOne.areas[1].maskPixels, [122,380,759,507])
  assert(!JSON.stringify(pageOne).includes('iVBOR'))
  await denied('redaction_batch_preview', { ...batchRequest, path: outside, pageNumber: 2 }, 'batch source grant')
  const batchOutput = path.join(root, 'batch.pdf')
  const receipts = [pageOne, pageTwo].map(p => ({ pageNumber: p.pageNumber, pagePreviewId: p.pagePreviewId }))
  const saveBatch = { ...batchRequest, output: batchOutput, batchId: pageOne.batchId, reviewedPages: receipts }
  for (const [name, overrides] of [
    ['missing', { reviewedPages: receipts.slice(1) }],
    ['duplicate', { reviewedPages: [receipts[0], receipts[0]] }],
    ['swapped', { reviewedPages: receipts.map(p => ({ ...p, pageNumber: 3 - p.pageNumber })) }],
    ['reordered', { areas: [...areas].reverse() }],
    ['source', { sourceSha256: '0'.repeat(64) }],
    ['destination', { output: path.join(deniedRoot, 'batch.pdf') }]
  ]) {
    await denied('redaction_batch_apply', { ...saveBatch, ...overrides }, 'batch ' + name)
    assert(!existsSync(batchOutput))
  }
  const batchSaved = await success('redaction_batch_apply', saveBatch)
  assert.equal(batchSaved.outputSha256, sha(batchOutput))
  assert.equal(batchSaved.outputPath, realpathSync(batchOutput))
  assert.equal(batchSaved.batchId, pageOne.batchId)
  assert.deepEqual(batchSaved.areas, pageOne.areas)
  await denied('redaction_batch_apply', saveBatch, 'reused batch output', 'REDACTION_OUTPUT_EXISTS')
  assert.deepEqual(readFileSync(source), original)

  const apply = { ...request, previewId: preview.preview_id, output }
  await denied('redaction_copy_apply', { ...apply, previewId: '0'.repeat(64) },
    'wrong preview token', 'REDACTION_SOURCE_CHANGED')
  await denied('redaction_copy_apply', { ...apply, rect: [.13,.20,.62,.31] },
    'changed rectangle', 'REDACTION_SOURCE_CHANGED')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'sentinel')
  await denied('redaction_copy_apply', { ...apply, output: occupied },
    'existing output', 'REDACTION_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'sentinel')
  await denied('redaction_copy_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') },
    'unapproved destination')
  const privateStage = mkdtempSync(path.join(root, '.ledgerpdf-edit-copy-'))
  const privatePdf = path.join(privateStage, 'draft.pdf')
  copyFileSync(source, privatePdf)
  await denied('redaction_copy_info', { path: privatePdf }, 'unpublished private source')
  const nested = path.join(privateStage, 'output.pdf')
  await denied('redaction_copy_apply', { ...apply, output: nested }, 'private stage destination')
  assert(!existsSync(nested))
  rmSync(privateStage, { recursive: true })
  const result = await success('redaction_copy_apply', apply)
  assert.equal(result.source_sha256, info.source_sha256)
  assert.equal(result.preview_id, preview.preview_id)
  assert.deepEqual(result.mask_pixels, preview.mask_pixels)
  assert.equal(result.output_path, realpathSync(output))
  assert.equal(result.output_sha256, sha(output))
  assert(readFileSync(source).equals(original), 'source PDF changed')
  const inspect = [
    'import pikepdf, pypdfium2 as pdfium, sys',
    'with pikepdf.open(sys.argv[1]) as saved:',
    '    assert len(saved.pages) == 2',
    '    for page in saved.pages:',
    "        assert '/Annots' not in page.obj",
    "        assert set(page.Resources.keys()) == {'/XObject'}",
    "        assert page.Resources.XObject.Im0.Subtype == pikepdf.Name.Image",
    '    with pdfium.PdfDocument(sys.argv[2]) as original:',
    '        for index in range(2):',
    '            page = original[index]',
    '            bitmap = page.render(scale=2, draw_annots=True, may_draw_forms=False, fill_color=(255,255,255,255))',
    "            expected = bytearray(bitmap.to_pil().convert('RGB').tobytes())",
    '            bitmap.close(); page.close()',
    '            width = int(saved.pages[index].Resources.XObject.Im0.Width)',
    '            if index == 0:',
    '                left, top, right, bottom = (int(v) for v in sys.argv[3:7])',
    '                for y in range(top, bottom):',
    '                    expected[(y*width+left)*3:(y*width+right)*3] = bytes((right-left)*3)',
    '            assert bytes(expected) == saved.pages[index].Resources.XObject.Im0.read_bytes()',
    'with pdfium.PdfDocument(sys.argv[1]) as saved:',
    '    for index in range(2):',
    '        page = saved[index]',
    '        text = page.get_textpage()',
    '        try: assert text.count_chars() == 0',
    '        finally: text.close(); page.close()'
  ].join('\n')
  const inspected = spawnSync(PY, ['-c', inspect, output, source,
    ...preview.mask_pixels.map(String)], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(inspected.status, 0, inspected.stderr)
  await denied('redaction_copy_apply', apply, 'reused output', 'REDACTION_OUTPUT_EXISTS')
  if (process.platform !== 'win32') {
    const revokedOutput = path.join(root, 'revoked.pdf')
    writeFileSync(path.join(root, 'arm-revoke'), 'go')
    const pending = call('redaction_copy_apply', { ...apply, output: revokedOutput })
    await waitFor(path.join(root, 'gate-revoke.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-revoke.go'), 'go')
    const revoked = await pending
    assert(revoked.error && !existsSync(revokedOutput),
      'revoked grant published copy: ' + revoked.body)
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(path.join(root, 'arm-revoke'))
    const liveOutput = path.join(root, 'live.pdf')
    writeFileSync(path.join(root, 'arm-live'), 'go')
    const livePending = call('redaction_copy_apply', { ...apply, output: liveOutput })
    await waitFor(path.join(root, 'gate-live.ready'))
    const socketPath = path.join(root, 'live.sock')
    const liveServer = createServer(socket => {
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
      assert(blocked.error && !existsSync(liveOutput),
        'live access published copy: ' + blocked.body)
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise(resolve => liveServer.close(resolve))
    }
  }
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter(name => name.startsWith('.ledgerpdf-edit-copy-')), [])
  console.log('Public redaction-copy MCP: scalar-only 144 DPI mask, all-page raster, stale/grant/live/exclusive publication OK')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
