/** Public MCP image-move acceptance with a synthetic, repeated image placement. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { appendFileSync, chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync, realpathSync,
  readdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '..', 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
assert(existsSync(SERVER), 'run npm run build:mcp first')
const PAGE_PT = 400
// Signed displayed-page displacement: negative right (moves left), positive down.
const DX = -20
const DY = 100
// The left page-one placement spans x 40..130 and displayed y 80..150 points (center 85, 115).
const SELECTED_RECT = [40 / PAGE_PT, 80 / PAGE_PT, 130 / PAGE_PT, 150 / PAGE_PT]
// Desired displayed center (65, 215) points, expressed as a normalized center.
const DESIRED_CENTER = [65 / PAGE_PT, 215 / PAGE_PT]
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-move-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-move-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'shared-image.pdf')
const originalPng = path.join(root, 'original.png')
const replacementPng = path.join(root, 'replacement.png')
const output = path.join(root, 'image-moved.pdf')
const restored = path.join(root, 'image-restored.pdf')
const liveEndpoint = path.join(root, 'live-endpoint.json')
const delayedEngine = path.join(root, 'delayed-image-engine.py')
const gateEnabled = path.join(root, 'gate-enabled')
const gateReady = path.join(root, 'gate-ready')
const gateGo = path.join(root, 'gate-go')
const targetsMode = path.join(root, 'targets-mode')

function sha(file) { return createHash('sha256').update(readFileSync(file)).digest('hex') }
function python(script, args = []) {
  const result = spawnSync(PY, ['-c', script, ...args], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr)
  return result.stdout
}
function fixture() {
  python(`
from PIL import Image, ImageDraw
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
import sys
base, replacement, output = sys.argv[1:]
for file, color in [(base, (18, 150, 64)), (replacement, (180, 42, 178))]:
    im = Image.new('RGB', (48, 36), color)
    ImageDraw.Draw(im).rectangle((4, 4, 11, 11), fill=(245, 245, 245))
    im.save(file, format='PNG')
c = Canvas(output, pagesize=(${PAGE_PT}, ${PAGE_PT}), pageCompression=0)
c.setFont('Helvetica', 13)
c.drawString(24, 370, 'Page one: identical resource, two uses')
c.drawImage(ImageReader(base), 40, 250, 90, 70)
c.drawImage(ImageReader(base), 225, 250, 90, 70)
c.showPage()
c.drawString(24, 370, 'Page two: same original resource')
c.drawImage(ImageReader(base), 150, 150, 90, 70)
c.showPage()
c.save()
`, [originalPng, replacementPng, source])
}
function rendered(file, pageIndex, rect) {
  return JSON.parse(python(`
import hashlib, json, pypdfium2 as pdfium, sys
doc=pdfium.PdfDocument(sys.argv[1]); page=doc[int(sys.argv[2])]
image=page.render(scale=2).to_pil().convert('RGB')
rect=json.loads(sys.argv[3]); x=round((rect[0]+rect[2])*image.width/2); y=round((rect[1]+rect[3])*image.height/2)
box=(round(rect[0]*image.width),round(rect[1]*image.height),
     round(rect[2]*image.width),round(rect[3]*image.height))
crop=image.crop(box)
print(json.dumps({'pixel':image.getpixel((x,y)),
    'blank':crop.getextrema()==((255,255),(255,255),(255,255)),
    'digest':hashlib.sha256(crop.tobytes()).hexdigest()}))
`, [file, String(pageIndex), JSON.stringify(rect)]))
}
function closeRect(actual, expected, label) {
  assert.equal(actual.length, 4, label)
  actual.forEach((value, i) => assert(Math.abs(value - expected[i]) <= 1e-4,
    `${label}: ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`))
}
// Every real listing of the square fixture carries the exact crop size in points.
function assertPagePoints(listing, label) {
  assert.equal(listing.pageWidthPt, PAGE_PT, `${label}: pageWidthPt`)
  assert.equal(listing.pageHeightPt, PAGE_PT, `${label}: pageHeightPt`)
}
// Client-side conversion the image_copy_targets description documents.
function round2(value) { return Math.round(value * 100) / 100 }
function centerOffsets(listing, rect, center) {
  assert(Number.isFinite(listing.pageWidthPt) && listing.pageWidthPt > 0, 'pageWidthPt unavailable')
  assert(Number.isFinite(listing.pageHeightPt) && listing.pageHeightPt > 0, 'pageHeightPt unavailable')
  return {
    dxPt: round2((center[0] - (rect[0] + rect[2]) / 2) * listing.pageWidthPt),
    dyPt: round2((center[1] - (rect[1] + rect[3]) / 2) * listing.pageHeightPt)
  }
}
let client
try {
  fixture()
  const sourceBytes = readFileSync(source)
  const sourceSha = sha(source)
  if (process.platform !== 'win32') {
    writeFileSync(delayedEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command=json.loads(sys.stdin.read())
if command.get('cmd') == 'image_copy_apply' and pathlib.Path(${JSON.stringify(gateEnabled)}).exists():
    pathlib.Path(${JSON.stringify(gateReady)}).write_text('ready')
    deadline=time.monotonic()+15
    while not pathlib.Path(${JSON.stringify(gateGo)}).exists():
        if time.monotonic()>deadline: raise TimeoutError('image-move gate timed out')
        time.sleep(.02)
reply=subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
out=reply.stdout
mode_file=pathlib.Path(${JSON.stringify(targetsMode)})
if command.get('cmd') == 'image_copy_targets' and mode_file.exists() and reply.returncode == 0:
    # Synthetic engine replies: an older engine without the pair, or malformed pairs.
    mode=mode_file.read_text()
    data=json.loads(out)
    result=data['result']
    if mode == 'omit':
        result.pop('pageWidthPt', None); result.pop('pageHeightPt', None)
    elif mode == 'width-only': result.pop('pageHeightPt', None)
    elif mode == 'height-only': result.pop('pageWidthPt', None)
    elif mode == 'zero': result['pageWidthPt']=0
    elif mode == 'negative': result['pageHeightPt']=-400
    elif mode == 'string': result['pageWidthPt']='400'
    elif mode == 'null': result['pageHeightPt']=None
    elif mode == 'infinite': result['pageWidthPt']='__WPT_INFINITE__'
    elif mode == 'extra':
        result['pngBase64']='AAAA'; result['pageImage']='AAAA'; result['targets'][0]['provenance']='private'
    else: raise ValueError('unknown targets mode')
    out=json.dumps(data).replace('"__WPT_INFINITE__"', '1e400') + '\\n'
sys.stdout.write(out); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(delayedEngine, 0o700)
  }
  const transport = new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: delayedEngine } : {}) } })
  client = new Client({ name: 'wpt-image-move-check', version: '1.0.0' })
  await client.connect(transport)
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['image_copy_targets', 'image_copy_preview', 'image_copy_apply',
    'image_move_preview', 'image_move_apply', 'edit_copy_restore']) {
    assert(names.includes(name), `missing ${name}`)
  }
  const call = async (name, args) => {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, text: (reply.content ?? []).map((item) => item.text ?? '').join('\n') }
  }
  const success = async (name, args) => {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.text}`)
    assert(!/beforeImage|afterImage|pageImage|pngBase64|provenance/.test(reply.text), 'image bytes or private metadata crossed MCP text')
    const parsed = JSON.parse(reply.text)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  const refused = async (name, args, reason, pattern) => {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${reason}: ${reply.text}`)
    assert(!/beforeImage|afterImage|pngBase64/.test(reply.text), `${name} leaked image data while refusing ${reason}`)
    if (pattern) assert.match(reply.text, pattern, `${name} refusal for ${reason} was not explained`)
    return reply.text
  }
  const statusBefore = (await call('binder_status', {})).text

  const first = await success('image_copy_targets', { path: source, pageNumber: 1, targetLimit: 1 })
  assert.equal(first.sha256, sourceSha)
  assert(first.targetCount >= 2 && first.capped && Number.isInteger(first.nextOffset), JSON.stringify(first))
  const secondWindow = await success('image_copy_targets', { path: source, pageNumber: 1,
    expectedSha256: sourceSha, targetOffset: first.nextOffset, targetLimit: 1 })
  const pageTwo = await success('image_copy_targets', { path: source, pageNumber: 2 })
  assert.equal(pageTwo.targetCount, 1)
  const pageOne = await success('image_copy_targets', { path: source, pageNumber: 1 })
  assert.equal(pageOne.targetCount, first.targetCount)
  assert.deepEqual(pageOne.targets.slice(0, 2), [...first.targets, ...secondWindow.targets])
  // The crop size pair is preserved on full listings, paginated windows and every page.
  for (const [label, listing] of [['first window', first], ['second window', secondWindow],
    ['page two', pageTwo], ['page one', pageOne]]) {
    assertPagePoints(listing, label)
    for (const item of listing.targets) {
      assert.deepEqual(Object.keys(item).sort(), ['height', 'id', 'rect', 'width'], `${label} target fields`)
      assert(Number.isInteger(item.width) && Number.isInteger(item.height), `${label} intrinsic size`)
    }
  }
  // Pick the left placement so the destination (left and down) stays blank and on the page.
  const [selected, control] = [first.targets[0], secondWindow.targets[0]]
    .sort((a, b) => a.rect[0] - b.rect[0])
  assert.notEqual(selected.id, control.id)
  closeRect(selected.rect, SELECTED_RECT, 'selected rect')
  assert.equal(selected.width, 48, 'selected intrinsic width')
  assert.equal(selected.height, 36, 'selected intrinsic height')
  // Convert the desired normalized center into exact point offsets with the listed pair.
  const converted = centerOffsets(first, selected.rect, DESIRED_CENTER)
  assert.deepEqual(converted, { dxPt: DX, dyPt: DY }, 'center conversion did not yield exact point offsets')

  if (process.platform !== 'win32') {
    try {
      // Older engine or unsupported geometry: both omitted is accepted, nothing else changes.
      writeFileSync(targetsMode, 'omit')
      const older = await success('image_copy_targets', { path: source, pageNumber: 1 })
      assert(!('pageWidthPt' in older) && !('pageHeightPt' in older), 'missing pair was invented')
      assert.deepEqual(older.targets, pageOne.targets, 'missing pair changed targets')
      assert.equal(older.sha256, sourceSha)
      assert.throws(() => centerOffsets(older, selected.rect, DESIRED_CENTER), /unavailable/)
      const olderWindow = await success('image_copy_targets', { path: source, pageNumber: 1,
        expectedSha256: sourceSha, targetOffset: first.nextOffset, targetLimit: 1 })
      assert(!('pageWidthPt' in olderWindow) && !('pageHeightPt' in olderWindow))
      assert.deepEqual(olderWindow.targets, secondWindow.targets)
      // Unknown fields stay stripped and the pair survives alongside them.
      writeFileSync(targetsMode, 'extra')
      const stripped = await success('image_copy_targets', { path: source, pageNumber: 1 })
      assertPagePoints(stripped, 'stripped listing')
      assert.deepEqual(stripped.targets, pageOne.targets, 'unknown target fields crossed MCP')
      for (const mode of ['width-only', 'height-only', 'zero', 'negative', 'string', 'null', 'infinite']) {
        writeFileSync(targetsMode, mode)
        await refused('image_copy_targets', { path: source, pageNumber: 1 }, `${mode} page size`,
          /pageWidthPt|pageHeightPt/)
        await refused('image_copy_targets', { path: source, pageNumber: 1, expectedSha256: sourceSha,
          targetOffset: first.nextOffset, targetLimit: 1 }, `${mode} page size in a window`,
          /pageWidthPt|pageHeightPt/)
      }
    } finally {
      rmSync(targetsMode, { force: true })
    }
    assertPagePoints(await success('image_copy_targets', { path: source, pageNumber: 1 }), 'restored engine')
  }
  const expectedMoved = [selected.rect[0] + DX / PAGE_PT, selected.rect[1] + DY / PAGE_PT,
    selected.rect[2] + DX / PAGE_PT, selected.rect[3] + DY / PAGE_PT]
  const originalSelected = rendered(source, 0, selected.rect)
  const originalDestination = rendered(source, 0, expectedMoved)
  const originalControl = rendered(source, 0, control.rect)
  const originalPageTwo = rendered(source, 1, pageTwo.targets[0].rect)
  assert(!originalSelected.blank, 'fixture image is not visible')
  assert(originalDestination.blank, 'fixture destination is not blank')

  const choice = { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, ...converted }

  // Denied and invalid preview requests.
  await refused('image_move_preview', { ...choice, path: path.join(deniedRoot, 'outside.pdf') }, 'unapproved PDF')
  await refused('image_move_preview', { ...choice, pageNumber: 0 }, 'zero page number')
  await refused('image_move_preview', { ...choice, expectedSha256: '0'.repeat(64) }, 'stale PDF', /changed/i)
  await refused('image_move_preview', { ...choice, dxPt: 0, dyPt: 0 }, 'zero displacement', /nonzero/i)
  await refused('image_move_preview', { ...choice, dxPt: -0, dyPt: 0 }, 'negative zero displacement', /nonzero/i)
  await refused('image_move_preview', { ...choice, dxPt: 1440.01 }, 'oversized dx')
  await refused('image_move_preview', { ...choice, dyPt: -2000 }, 'oversized dy')
  await refused('image_move_preview', { ...choice, dxPt: -20.125 }, 'three decimals', /two decimal/i)
  await refused('image_move_preview', { ...choice, dyPt: '100' }, 'string displacement')
  await refused('image_move_preview', { ...choice, dyPt: undefined }, 'missing dy')
  await refused('image_move_preview', { ...choice, replacementPath: replacementPng }, 'replacement path', /no replacement/i)
  await refused('image_move_preview', { ...choice, expectedReplacementSha256: sha(replacementPng) },
    'replacement digest', /no replacement/i)
  await refused('image_move_preview', { ...choice, replacementId: 'img-1' }, 'replacement id', /no replacement/i)
  await refused('image_move_preview', { ...choice, operation: 'replace' }, 'replace operation')
  await refused('image_move_preview', { ...choice, targetId: 'not-a-target' }, 'unknown target')

  const preview = await success('image_move_preview', { ...choice, operation: 'move' })
  assert.equal(preview.sha256, sourceSha)
  assert.equal(preview.pageNumber, 1)
  assert.equal(preview.pageIndex, 0)
  assert.equal(preview.targetId, selected.id)
  assert.equal(preview.operation, 'move')
  assert.equal(preview.dxPt, DX)
  assert.equal(preview.dyPt, DY)
  assert.deepEqual(preview.rect, selected.rect)
  closeRect(preview.movedRect, expectedMoved, 'movedRect')
  // The converted offsets land the target center on the desired normalized center, size unchanged.
  const movedCenter = [(preview.movedRect[0] + preview.movedRect[2]) / 2,
    (preview.movedRect[1] + preview.movedRect[3]) / 2]
  movedCenter.forEach((value, i) => assert(Math.abs(value - DESIRED_CENTER[i]) <= 1e-4,
    `moved center ${JSON.stringify(movedCenter)} != desired ${JSON.stringify(DESIRED_CENTER)}`))
  assert(Math.abs((preview.movedRect[2] - preview.movedRect[0]) * first.pageWidthPt - 90) <= 0.01, 'moved width in points')
  assert(Math.abs((preview.movedRect[3] - preview.movedRect[1]) * first.pageHeightPt - 70) <= 0.01, 'moved height in points')
  assert.equal(preview.before, 'page image')
  assert.equal(preview.after, 'moved image')
  assert(Number.isInteger(preview.affectedLinks) && preview.affectedLinks >= 0)
  assert(preview.previewId)
  for (const key of ['replacementSha256', 'replacementPath', 'replacementId', 'output'])
    assert(!(key in preview), `move preview exposed ${key}`)

  // A two-decimal displacement is a distinct preview, never interchangeable.
  const decimalPreview = await success('image_move_preview', { ...choice, dxPt: -20.25, dyPt: 100.5 })
  assert.equal(decimalPreview.dxPt, -20.25)
  assert.equal(decimalPreview.dyPt, 100.5)
  assert.notEqual(decimalPreview.previewId, preview.previewId)

  // A replacement preview of the same occurrence, for cross-mode refusal.
  const replacePreview = await success('image_copy_preview', { path: source, pageNumber: 1,
    targetId: selected.id, expectedSha256: sourceSha, replacementPath: replacementPng,
    expectedReplacementSha256: sha(replacementPng) })
  assert.equal(replacePreview.replacementSha256, sha(replacementPng))

  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'sentinel')
  const apply = { ...choice, previewId: preview.previewId, output }
  for (const [scenario, override] of [
    ['other-occurrence', { targetId: control.id }],
    ['other-page', { pageNumber: 2, targetId: pageTwo.targets[0].id }],
    ['other-displacement', { dxPt: -20.25, dyPt: 100.5 }],
    ['wrong-move-preview', { previewId: decimalPreview.previewId }],
    ['replacement-preview', { previewId: replacePreview.previewId }],
    ['unknown-preview', { previewId: 'stale-preview-id' }],
    ['stale-source-digest', { expectedSha256: '0'.repeat(64) }],
    ['mixed-replacement', { replacementPath: replacementPng, expectedReplacementSha256: sha(replacementPng) }],
    ['mixed-replacement-id', { replacementId: 'img-1' }],
    ['zero-move', { dxPt: 0, dyPt: 0 }],
    ['imprecise-move', { dxPt: -20.001 }]
  ]) {
    const destination = path.join(root, scenario + '.pdf')
    await refused('image_move_apply', { ...apply, ...override, output: destination }, scenario)
    assert(!existsSync(destination), `${scenario} published a copy`)
  }
  const crossMode = path.join(root, 'cross-mode.pdf')
  await refused('image_copy_apply', { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, replacementPath: replacementPng,
    expectedReplacementSha256: sha(replacementPng), previewId: preview.previewId, output: crossMode },
  'move preview used for replacement')
  assert(!existsSync(crossMode), 'replacement apply published with a move preview')
  await refused('image_move_apply', { ...apply, output: collision }, 'existing output', /overwrite/i)
  assert.equal(readFileSync(collision, 'utf8'), 'sentinel')
  await refused('image_move_apply', { ...apply, output: source }, 'source overwrite')
  await refused('image_move_apply', { ...apply, output: path.join(deniedRoot, 'no.pdf') }, 'unapproved output')
  await refused('image_move_apply', { ...apply, path: path.join(deniedRoot, 'outside.pdf') }, 'unapproved source')
  assert(readFileSync(source).equals(sourceBytes), 'refusals changed the source PDF')

  const applied = await success('image_move_apply', apply)
  assert.equal(applied.output, realpathSync(output))
  assert.equal(applied.outputSha256, sha(output))
  assert.equal(applied.sha256, sourceSha)
  assert.equal(applied.pageNumber, 1)
  assert.equal(applied.targetId, selected.id)
  assert.equal(applied.previewId, preview.previewId)
  assert.equal(applied.operation, 'move')
  assert.equal(applied.dxPt, DX)
  assert.equal(applied.dyPt, DY)
  assert.deepEqual(applied.rect, selected.rect)
  assert.deepEqual(applied.movedRect, preview.movedRect)
  assert.equal(applied.before, 'page image')
  assert.equal(applied.after, 'moved image')
  assert(!('replacementSha256' in applied), 'move result exposed replacementSha256')
  assert(readFileSync(source).equals(sourceBytes), 'source PDF changed')

  const afterOrigin = rendered(output, 0, selected.rect)
  const afterDestination = rendered(output, 0, preview.movedRect)
  const afterControl = rendered(output, 0, control.rect)
  const afterPageTwo = rendered(output, 1, pageTwo.targets[0].rect)
  assert(afterOrigin.blank, 'original placement was not vacated')
  assert.deepEqual(afterDestination.pixel, originalSelected.pixel, 'moved image is not at the destination')
  assert.equal(afterDestination.digest, originalSelected.digest, 'moved image pixels changed')
  assert.deepEqual(afterControl, originalControl, 'control placement changed')
  assert.deepEqual(afterPageTwo, originalPageTwo, 'other page changed')
  await refused('image_move_apply', apply, 'reused output')

  const edited = await success('image_copy_targets', { path: output, pageNumber: 1 })
  assert.equal(edited.parentSha256, sourceSha)
  assert.equal(edited.targetCount, first.targetCount)
  assertPagePoints(edited, 'edited copy')
  assert(edited.targets.some((target) => target.width === selected.width && target.height === selected.height &&
    target.rect.every((value, i) => Math.abs(value - preview.movedRect[i]) <= 1e-4)), 'moved target not listed')
  const restoreResult = await success('edit_copy_restore', { path: output, expectedSha256: sha(output),
    originalPath: source, output: restored })
  assert.equal(restoreResult.outputSha256, sourceSha)
  assert(readFileSync(restored).equals(sourceBytes), 'restore did not recover original bytes')

  const staleSource = path.join(root, 'stale-source.pdf')
  copyFileSync(source, staleSource)
  const staleTargets = await success('image_copy_targets', { path: staleSource, pageNumber: 1 })
  assertPagePoints(staleTargets, 'copied source')
  const staleSelected = [...staleTargets.targets].sort((a, b) => a.rect[0] - b.rect[0])[0]
  const staleChoice = { ...choice, path: staleSource, expectedSha256: staleTargets.sha256,
    targetId: staleSelected.id }
  const staleSourcePreview = await success('image_move_preview', staleChoice)
  appendFileSync(staleSource, '\n% changed after preview\n')
  const staleSourceOutput = path.join(root, 'stale-source-output.pdf')
  await refused('image_move_apply', { ...staleChoice, previewId: staleSourcePreview.previewId,
    output: staleSourceOutput }, 'changed PDF after preview')
  assert(!existsSync(staleSourceOutput))

  if (process.platform !== 'win32') {
    const racePreview = await success('image_move_preview', choice)
    const raceOutput = path.join(root, 'revoked-output.pdf')
    writeFileSync(gateEnabled, 'go')
    const pending = call('image_move_apply', { ...choice, previewId: racePreview.previewId, output: raceOutput })
    for (let i = 0; i < 500 && !existsSync(gateReady); i++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(gateReady), 'timed out waiting for engine gate')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(gateGo, 'go')
    const revoked = await pending
    assert(revoked.error, `mid-flight grant revoke published a PDF: ${revoked.text}`)
    assert(!existsSync(raceOutput))
    assert(!readdirSync(root).some((name) => name.startsWith('.ledgerpdf-edit-copy-')),
      'private stage remained after revoked grant')
    rmSync(gateEnabled, { force: true })
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))

    const livePreview = await success('image_move_preview', choice)
    const liveOutput = path.join(root, 'live-output.pdf')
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
      await refused('image_move_apply', { ...choice, previewId: livePreview.previewId,
        output: liveOutput }, 'active live reviewer')
      assert(!existsSync(liveOutput))
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise((resolve) => liveServer.close(resolve))
    }
  }
  assert(readFileSync(source).equals(sourceBytes), 'source PDF changed')
  assert.equal((await call('binder_status', {})).text, statusBefore, 'image-move changed binder state')
  console.log('PASS image-move MCP: exact page points on all listings, normalized center converted to a point move, ' +
    'missing pair accepted, partial and malformed pairs refused, ' +
    'single occurrence moved left and down, pixels intact, shared resource isolation, ' +
    'mixed and invalid fields refused, stale and wrong previews refused, permissions, collision, live, restore, unchanged binder')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
