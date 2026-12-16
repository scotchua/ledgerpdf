/** Public MCP image-resize acceptance with a synthetic, repeated image placement. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { appendFileSync, chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync,
  realpathSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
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
const GROW = 150
const SHRINK = 50
// The left page-one placement spans x 40..130 and displayed y 80..150 points (center 85, 115).
const SELECTED_RECT = [40 / PAGE_PT, 80 / PAGE_PT, 130 / PAGE_PT, 150 / PAGE_PT]
const PREVIEW_KEYS = ['affectedLinks', 'after', 'before', 'operation', 'pageIndex', 'pageNumber', 'previewId',
  'rect', 'resizedRect', 'scalePct', 'sha256', 'targetId']
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-resize-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-resize-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'shared-image.pdf')
const originalPng = path.join(root, 'original.png')
const replacementPng = path.join(root, 'replacement.png')
const output = path.join(root, 'image-resized.pdf')
const restored = path.join(root, 'image-restored.pdf')
const liveEndpoint = path.join(root, 'live-endpoint.json')
const delayedEngine = path.join(root, 'delayed-image-engine.py')
const gateEnabled = path.join(root, 'gate-enabled')
const gateReady = path.join(root, 'gate-ready')
const gateGo = path.join(root, 'gate-go')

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
// Pixel colour at a normalized displayed point.
function pixelAt(file, pageIndex, point) {
  return JSON.parse(python(`
import json, pypdfium2 as pdfium, sys
doc=pdfium.PdfDocument(sys.argv[1]); page=doc[int(sys.argv[2])]
image=page.render(scale=2).to_pil().convert('RGB')
x, y = json.loads(sys.argv[3])
print(json.dumps(image.getpixel((round(x*image.width), round(y*image.height)))))
`, [file, String(pageIndex), JSON.stringify(point)]))
}
// Raw image XObject bytes and intrinsic sizes on every page: a resize must leave them identical.
function imageResources(file) {
  return JSON.parse(python(`
import hashlib, json, pikepdf, sys
out=[]
with pikepdf.open(sys.argv[1]) as pdf:
    for number, page in enumerate(pdf.pages):
        xobjects=page.obj.get('/Resources', {}).get('/XObject', {})
        found=set()
        for name in xobjects.keys():
            obj=xobjects[name]
            if obj.get('/Subtype') != '/Image': continue
            found.add((int(obj.get('/Width')), int(obj.get('/Height')),
                hashlib.sha256(obj.read_raw_bytes()).hexdigest()))
        out.append([list(item) for item in sorted(found)])
print(json.dumps(out))
`, [file]))
}
function closeRect(actual, expected, label) {
  assert.equal(actual.length, 4, label)
  actual.forEach((value, i) => assert(Math.abs(value - expected[i]) <= 1e-4,
    `${label}: ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`))
}
function scaledRect(rect, pct) {
  const factor = pct / 100
  const cx = (rect[0] + rect[2]) / 2
  const cy = (rect[1] + rect[3]) / 2
  const halfW = (rect[2] - rect[0]) * factor / 2
  const halfH = (rect[3] - rect[1]) * factor / 2
  return [cx - halfW, cy - halfH, cx + halfW, cy + halfH]
}
// Uniform physical scale about the same center, aspect ratio preserved.
function assertScaled(rect, resized, pct, listing, label) {
  const factor = pct / 100
  const center = (r) => [(r[0] + r[2]) / 2, (r[1] + r[3]) / 2]
  center(resized).forEach((value, i) => assert(Math.abs(value - center(rect)[i]) <= 1e-4,
    `${label}: center moved ${JSON.stringify(center(resized))} != ${JSON.stringify(center(rect))}`))
  const widthPt = (r) => (r[2] - r[0]) * listing.pageWidthPt
  const heightPt = (r) => (r[3] - r[1]) * listing.pageHeightPt
  assert(Math.abs(widthPt(resized) - widthPt(rect) * factor) <= 0.01, `${label}: width in points`)
  assert(Math.abs(heightPt(resized) - heightPt(rect) * factor) <= 0.01, `${label}: height in points`)
  assert(Math.abs(widthPt(resized) / heightPt(resized) - widthPt(rect) / heightPt(rect)) <= 1e-3,
    `${label}: aspect ratio changed`)
}
function noStage() {
  return !readdirSync(root).some((name) => name.startsWith('.ledgerpdf-edit-copy-'))
}
async function waitFor(predicate, label) {
  for (let i = 0; i < 500 && !predicate(); i++) await new Promise((resolve) => setTimeout(resolve, 20))
  assert(predicate(), `timed out waiting for ${label}`)
}

let client, competitor
try {
  fixture()
  const sourceBytes = readFileSync(source)
  const sourceSha = sha(source)
  const sourceResources = imageResources(source)
  if (process.platform !== 'win32') {
    // Each gated apply drops a ready marker named for its process, then waits for go.
    writeFileSync(delayedEngine, `#!${PY}\n` + `
import json, os, pathlib, subprocess, sys, time
command=json.loads(sys.stdin.read())
if command.get('cmd') == 'image_copy_apply' and pathlib.Path(${JSON.stringify(gateEnabled)}).exists():
    ready=pathlib.Path(${JSON.stringify(gateReady)}); ready.mkdir(exist_ok=True)
    (ready / str(os.getpid())).write_text('ready')
    deadline=time.monotonic()+15
    while not pathlib.Path(${JSON.stringify(gateGo)}).exists():
        if time.monotonic()>deadline: raise TimeoutError('image-resize gate timed out')
        time.sleep(.02)
reply=subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(delayedEngine, 0o700)
  }
  const transport = () => new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: delayedEngine } : {}) } })
  client = new Client({ name: 'wpt-image-resize-check', version: '1.0.0' })
  await client.connect(transport())
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['image_copy_targets', 'image_copy_preview', 'image_copy_apply', 'image_move_preview',
    'image_move_apply', 'image_resize_preview', 'image_resize_apply', 'edit_copy_restore']) {
    assert(names.includes(name), `missing ${name}`)
  }
  const call = async (name, args, actor = client) => {
    const reply = await actor.callTool({ name, arguments: args })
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

  const pageOne = await success('image_copy_targets', { path: source, pageNumber: 1 })
  const pageTwo = await success('image_copy_targets', { path: source, pageNumber: 2 })
  assert.equal(pageOne.sha256, sourceSha)
  assert.equal(pageOne.pageWidthPt, PAGE_PT)
  assert.equal(pageOne.pageHeightPt, PAGE_PT)
  assert.equal(pageTwo.targetCount, 1)
  const [selected, control] = [...pageOne.targets].sort((a, b) => a.rect[0] - b.rect[0])
  assert.notEqual(selected.id, control.id)
  closeRect(selected.rect, SELECTED_RECT, 'selected rect')
  const expectedGrown = scaledRect(selected.rect, GROW)
  const expectedShrunk = scaledRect(selected.rect, SHRINK)
  // A point inside the grown placement but left of the original one.
  const ringPoint = [(expectedGrown[0] + selected.rect[0]) / 2, (selected.rect[1] + selected.rect[3]) / 2]
  const originalSelected = rendered(source, 0, selected.rect)
  const originalControl = rendered(source, 0, control.rect)
  const originalPageTwo = rendered(source, 1, pageTwo.targets[0].rect)
  assert(!originalSelected.blank, 'fixture image is not visible')
  assert.deepEqual(pixelAt(source, 0, ringPoint), [255, 255, 255], 'fixture ring is not blank')

  const choice = { path: source, pageNumber: 1, targetId: selected.id, expectedSha256: sourceSha, scalePct: GROW }

  // Denied, malformed and mixed preview requests.
  await refused('image_resize_preview', { ...choice, path: path.join(deniedRoot, 'outside.pdf') }, 'unapproved PDF')
  await refused('image_resize_preview', { ...choice, pageNumber: 0 }, 'zero page number')
  await refused('image_resize_preview', { ...choice, expectedSha256: '0'.repeat(64) }, 'stale PDF', /changed/i)
  await refused('image_resize_preview', { ...choice, targetId: 'not-a-target' }, 'unknown target')
  await refused('image_resize_preview', { ...choice, scalePct: 100 }, 'identity scale', /100/)
  for (const [label, scalePct] of [['below minimum', 9], ['above maximum', 401], ['zero', 0], ['negative', -150],
    ['fractional', 150.5], ['string', '150'], ['null', null], ['missing', undefined]]) {
    await refused('image_resize_preview', { ...choice, scalePct }, `${label} scalePct`)
  }
  for (const [field, value] of [['dxPt', 10], ['dyPt', -10], ['replacementPath', replacementPng],
    ['replacementId', 'img-1'], ['expectedReplacementSha256', sha(replacementPng)]]) {
    await refused('image_resize_preview', { ...choice, [field]: value }, `mixed ${field}`, new RegExp(field))
  }
  await refused('image_resize_preview', { ...choice, operation: 'move' }, 'move operation')
  await refused('image_resize_preview', { ...choice, operation: 'replace' }, 'replace operation')

  // scalePct is refused on the move and replacement tools.
  await refused('image_move_preview', { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, dxPt: -20, dyPt: 100, scalePct: GROW }, 'scalePct on move', /scalePct/)
  await refused('image_copy_preview', { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, replacementPath: replacementPng, scalePct: GROW }, 'scalePct on replace', /scalePct/)

  const preview = await success('image_resize_preview', { ...choice, operation: 'resize' })
  assert.deepEqual(Object.keys(preview).sort(), PREVIEW_KEYS, 'resize preview fields')
  assert.equal(preview.sha256, sourceSha)
  assert.equal(preview.pageNumber, 1)
  assert.equal(preview.pageIndex, 0)
  assert.equal(preview.targetId, selected.id)
  assert.equal(preview.operation, 'resize')
  assert.equal(preview.scalePct, GROW)
  assert.deepEqual(preview.rect, selected.rect)
  closeRect(preview.resizedRect, expectedGrown, 'grown resizedRect')
  assertScaled(preview.rect, preview.resizedRect, GROW, pageOne, 'grown preview')
  assert(Math.abs((preview.resizedRect[2] - preview.resizedRect[0]) * PAGE_PT - 135) <= 0.01, 'grown width in points')
  assert(Math.abs((preview.resizedRect[3] - preview.resizedRect[1]) * PAGE_PT - 105) <= 0.01, 'grown height in points')
  assert.equal(preview.before, 'page image')
  assert.equal(preview.after, 'resized image')
  assert(Number.isInteger(preview.affectedLinks) && preview.affectedLinks >= 0)
  assert(preview.previewId)

  // Another percentage is a distinct preview, never interchangeable.
  const shrinkPreview = await success('image_resize_preview', { ...choice, scalePct: SHRINK })
  assert.equal(shrinkPreview.scalePct, SHRINK)
  closeRect(shrinkPreview.resizedRect, expectedShrunk, 'shrunk resizedRect')
  assertScaled(shrinkPreview.rect, shrinkPreview.resizedRect, SHRINK, pageOne, 'shrunk preview')
  assert.notEqual(shrinkPreview.previewId, preview.previewId)
  const controlPreview = await success('image_resize_preview', { ...choice, targetId: control.id })
  assert.notEqual(controlPreview.previewId, preview.previewId)
  const repeat = await success('image_resize_preview', choice)
  assert.equal(repeat.previewId, preview.previewId, 'resize preview id is not deterministic')

  // Move and replacement previews of the same occurrence, for cross-mode refusal.
  const movePreview = await success('image_move_preview', { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, dxPt: -20, dyPt: 100 })
  const replacePreview = await success('image_copy_preview', { path: source, pageNumber: 1,
    targetId: selected.id, expectedSha256: sourceSha, replacementPath: replacementPng,
    expectedReplacementSha256: sha(replacementPng) })

  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'sentinel')
  const apply = { ...choice, previewId: preview.previewId, output }
  for (const [scenario, override] of [
    ['other-occurrence', { targetId: control.id }],
    ['other-page', { pageNumber: 2, targetId: pageTwo.targets[0].id }],
    ['other-scale', { scalePct: SHRINK }],
    ['wrong-resize-preview', { previewId: shrinkPreview.previewId }],
    ['control-preview', { previewId: controlPreview.previewId }],
    ['move-preview', { previewId: movePreview.previewId }],
    ['replacement-preview', { previewId: replacePreview.previewId }],
    ['unknown-preview', { previewId: 'stale-preview-id' }],
    ['stale-source-digest', { expectedSha256: '0'.repeat(64) }],
    ['identity-scale', { scalePct: 100 }],
    ['fractional-scale', { scalePct: 150.5 }],
    ['oversized-scale', { scalePct: 401 }],
    ['mixed-offsets', { dxPt: -20, dyPt: 100 }],
    ['mixed-replacement', { replacementPath: replacementPng, expectedReplacementSha256: sha(replacementPng) }],
    ['mixed-replacement-id', { replacementId: 'img-1' }],
    ['move-operation', { operation: 'move' }]
  ]) {
    const destination = path.join(root, scenario + '.pdf')
    await refused('image_resize_apply', { ...apply, ...override, output: destination }, scenario)
    assert(!existsSync(destination), `${scenario} published a copy`)
  }
  // A resize preview cannot drive a move or replacement apply, and scalePct is refused there.
  for (const [tool, args, label] of [
    ['image_move_apply', { path: source, pageNumber: 1, targetId: selected.id, expectedSha256: sourceSha,
      dxPt: -20, dyPt: 100, previewId: preview.previewId }, 'resize preview used for move'],
    ['image_move_apply', { path: source, pageNumber: 1, targetId: selected.id, expectedSha256: sourceSha,
      dxPt: -20, dyPt: 100, previewId: movePreview.previewId, scalePct: GROW }, 'scalePct on move apply'],
    ['image_copy_apply', { path: source, pageNumber: 1, targetId: selected.id, expectedSha256: sourceSha,
      replacementPath: replacementPng, expectedReplacementSha256: sha(replacementPng),
      previewId: preview.previewId }, 'resize preview used for replacement'],
    ['image_copy_apply', { path: source, pageNumber: 1, targetId: selected.id, expectedSha256: sourceSha,
      replacementPath: replacementPng, expectedReplacementSha256: sha(replacementPng),
      previewId: replacePreview.previewId, scalePct: GROW }, 'scalePct on replacement apply']
  ]) {
    const destination = path.join(root, label.replaceAll(' ', '-') + '.pdf')
    await refused(tool, { ...args, output: destination }, label, /scalePct/.test(label) ? /scalePct/ : undefined)
    assert(!existsSync(destination), `${label} published a copy`)
  }
  await refused('image_resize_apply', { ...apply, output: collision }, 'existing output', /overwrite/i)
  assert.equal(readFileSync(collision, 'utf8'), 'sentinel')
  await refused('image_resize_apply', { ...apply, output: source }, 'source overwrite')
  await refused('image_resize_apply', { ...apply, output: path.join(deniedRoot, 'no.pdf') }, 'unapproved output')
  await refused('image_resize_apply', { ...apply, path: path.join(deniedRoot, 'outside.pdf') }, 'unapproved source')
  assert(readFileSync(source).equals(sourceBytes), 'refusals changed the source PDF')
  assert(noStage(), 'private stage remained after refusals')

  const applied = await success('image_resize_apply', apply)
  assert.deepEqual(Object.keys(applied).sort(), [...PREVIEW_KEYS, 'output', 'outputSha256'].sort(), 'resize result fields')
  assert.equal(applied.output, realpathSync(output))
  assert.equal(applied.outputSha256, sha(output))
  assert.equal(applied.sha256, sourceSha)
  assert.equal(applied.pageNumber, 1)
  assert.equal(applied.targetId, selected.id)
  assert.equal(applied.previewId, preview.previewId)
  assert.equal(applied.operation, 'resize')
  assert.equal(applied.scalePct, GROW)
  assert.deepEqual(applied.rect, selected.rect)
  assert.deepEqual(applied.resizedRect, preview.resizedRect)
  assertScaled(applied.rect, applied.resizedRect, GROW, pageOne, 'saved resize')
  assert.equal(applied.before, 'page image')
  assert.equal(applied.after, 'resized image')
  assert(readFileSync(source).equals(sourceBytes), 'source PDF changed')
  assert(noStage(), 'private stage remained after publish')

  // Rendered result: same center colour, grown into the ring, everything else untouched.
  const afterResized = rendered(output, 0, applied.resizedRect)
  assert(!afterResized.blank, 'resized image is not visible')
  assert.deepEqual(afterResized.pixel, originalSelected.pixel, 'resized image center changed colour')
  assert.notDeepEqual(pixelAt(output, 0, ringPoint), [255, 255, 255], 'image did not grow about its center')
  assert.deepEqual(rendered(output, 0, control.rect), originalControl, 'control placement changed')
  assert.deepEqual(rendered(output, 1, pageTwo.targets[0].rect), originalPageTwo, 'other page changed')
  // Pixel dimensions and resource bytes are unchanged.
  assert.deepEqual(imageResources(output), sourceResources, 'image resource bytes or dimensions changed')
  await refused('image_resize_apply', apply, 'reused output', /overwrite/i)

  const edited = await success('image_copy_targets', { path: output, pageNumber: 1 })
  assert.equal(edited.parentSha256, sourceSha)
  assert.equal(edited.targetCount, pageOne.targetCount)
  assert(edited.targets.some((target) => target.width === selected.width && target.height === selected.height &&
    target.rect.every((value, i) => Math.abs(value - applied.resizedRect[i]) <= 1e-4)), 'resized target not listed')
  const restoreResult = await success('edit_copy_restore', { path: output, expectedSha256: sha(output),
    originalPath: source, output: restored })
  assert.equal(restoreResult.outputSha256, sourceSha)
  assert(readFileSync(restored).equals(sourceBytes), 'restore did not recover original bytes')

  // A shrink applies too, and vacates the original corners.
  const shrunkOutput = path.join(root, 'image-shrunk.pdf')
  const shrunk = await success('image_resize_apply', { ...choice, scalePct: SHRINK,
    previewId: shrinkPreview.previewId, output: shrunkOutput })
  assert.deepEqual(shrunk.resizedRect, shrinkPreview.resizedRect)
  assert.deepEqual(rendered(shrunkOutput, 0, shrunk.resizedRect).pixel, originalSelected.pixel, 'shrunk center colour')
  assert.deepEqual(pixelAt(shrunkOutput, 0, [(selected.rect[0] + expectedShrunk[0]) / 2,
    (selected.rect[1] + selected.rect[3]) / 2]), [255, 255, 255], 'shrink did not vacate the original edge')
  assert.deepEqual(imageResources(shrunkOutput), sourceResources, 'shrink changed image resources')

  // A source changed after preview is refused.
  const staleSource = path.join(root, 'stale-source.pdf')
  copyFileSync(source, staleSource)
  const staleTargets = await success('image_copy_targets', { path: staleSource, pageNumber: 1 })
  const staleSelected = [...staleTargets.targets].sort((a, b) => a.rect[0] - b.rect[0])[0]
  const staleChoice = { ...choice, path: staleSource, expectedSha256: staleTargets.sha256, targetId: staleSelected.id }
  const staleSourcePreview = await success('image_resize_preview', staleChoice)
  appendFileSync(staleSource, '\n% changed after preview\n')
  const staleSourceOutput = path.join(root, 'stale-source-output.pdf')
  await refused('image_resize_apply', { ...staleChoice, previewId: staleSourcePreview.previewId,
    output: staleSourceOutput }, 'changed PDF after preview', /changed/i)
  assert(!existsSync(staleSourceOutput))

  if (process.platform !== 'win32') {
    // Exclusive publish: two in-flight applies to one destination publish exactly one copy.
    const raceOutput = path.join(root, 'exclusive-output.pdf')
    mkdirSync(gateReady, { recursive: true })
    writeFileSync(gateEnabled, 'go')
    // Each server serializes requests, so two processes must cross the publish barrier.
    competitor = new Client({ name: 'wpt-image-resize-competitor', version: '1.0.0' })
    await competitor.connect(transport())
    const racers = [
      call('image_resize_apply', { ...apply, output: raceOutput }),
      call('image_resize_apply', { ...apply, output: raceOutput }, competitor)
    ]
    try {
      await waitFor(() => readdirSync(gateReady).length >= 2, 'both gated applies')
    } finally {
      writeFileSync(gateGo, 'go')
    }
    const results = await Promise.all(racers)
    const winners = results.filter((result) => !result.error)
    assert.equal(winners.length, 1, `exclusive publish: ${results.map((r) => r.text).join(' | ')}`)
    assert.match(results.find((result) => result.error).text, /overwrite/i)
    assert.equal(JSON.parse(winners[0].text).result.outputSha256, sha(raceOutput))
    assert(noStage(), 'private stage remained after exclusive publish race')
    rmSync(gateEnabled, { force: true })
    rmSync(gateGo, { force: true })
    rmSync(gateReady, { recursive: true, force: true })

    // Mid-flight grant revocation publishes nothing and cleans the stage.
    const revokedOutput = path.join(root, 'revoked-output.pdf')
    mkdirSync(gateReady, { recursive: true })
    writeFileSync(gateEnabled, 'go')
    const pending = call('image_resize_apply', { ...apply, output: revokedOutput })
    await waitFor(() => readdirSync(gateReady).length >= 1, 'engine gate')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(gateGo, 'go')
    const revoked = await pending
    assert(revoked.error, `mid-flight grant revoke published a PDF: ${revoked.text}`)
    assert(!existsSync(revokedOutput))
    assert(noStage(), 'private stage remained after revoked grant')
    rmSync(gateEnabled, { force: true })
    rmSync(gateGo, { force: true })
    rmSync(gateReady, { recursive: true, force: true })
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))

    // An active live reviewer refuses apply.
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
      await refused('image_resize_apply', { ...apply, output: liveOutput }, 'active live reviewer')
      assert(!existsSync(liveOutput))
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise((resolve) => liveServer.close(resolve))
    }
  }
  assert(readFileSync(source).equals(sourceBytes), 'source PDF changed')
  assert.equal((await call('binder_status', {})).text, statusBefore, 'image-resize changed binder state')
  console.log('PASS image-resize MCP: uniform scale about a fixed center in page points, grow and shrink, ' +
    'pixels and resource bytes intact, shared resource isolation, malformed and mixed fields refused on all three ' +
    'image operations, stale and cross-mode previews refused, permissions, collision, exclusive publish, ' +
    'revoked grant, live, restore, unchanged binder')
} finally {
  await competitor?.close()
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
