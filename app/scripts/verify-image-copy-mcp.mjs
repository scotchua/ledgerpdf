/** Public MCP image-copy acceptance with synthetic, repeated image placements. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { appendFileSync, chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync, realpathSync,
  readdirSync, rmSync, truncateSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-copy-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-image-copy-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'shared-image.pdf')
const originalPng = path.join(root, 'original.png')
const replacementPng = path.join(root, 'replacement.png')
const translucentPng = path.join(root, 'translucent.png')
const wrongShapePng = path.join(root, 'wrong-shape.png')
const output = path.join(root, 'image-replaced.pdf')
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
base, replacement, translucent, wrong_shape, output = sys.argv[1:]
for file, color in [(base, (18, 150, 64)), (replacement, (180, 42, 178))]:
    im = Image.new('RGB', (48, 36), color)
    ImageDraw.Draw(im).rectangle((4, 4, 11, 11), fill=(245, 245, 245))
    im.save(file, format='PNG')
Image.new('RGBA', (48, 36), (180, 42, 178, 140)).save(translucent, format='PNG')
Image.new('RGB', (48, 48), (180, 42, 178)).save(wrong_shape, format='PNG')
c = Canvas(output, pagesize=(400, 400), pageCompression=0)
c.setFont('Helvetica', 13)
c.drawString(24, 370, 'Page one: identical resource, two uses')
c.drawImage(ImageReader(base), 40, 250, 90, 70)
c.drawImage(ImageReader(base), 225, 250, 90, 70)
c.showPage()
c.drawString(24, 370, 'Page two: same original resource')
c.drawImage(ImageReader(base), 150, 150, 90, 70)
c.showPage()
c.save()
`, [originalPng, replacementPng, translucentPng, wrongShapePng, source])
}
function rendered(file, pageIndex, rect) {
  return JSON.parse(python(`
import hashlib, json, pypdfium2 as pdfium, sys
doc=pdfium.PdfDocument(sys.argv[1]); page=doc[int(sys.argv[2])]
image=page.render(scale=2).to_pil().convert('RGB')
rect=json.loads(sys.argv[3]); x=round((rect[0]+rect[2])*image.width/2); y=round((rect[1]+rect[3])*image.height/2)
box=(round(rect[0]*image.width),round(rect[1]*image.height),
     round(rect[2]*image.width),round(rect[3]*image.height))
print(json.dumps({'pixel':image.getpixel((x,y)),
    'digest':hashlib.sha256(image.crop(box).tobytes()).hexdigest()}))
`, [file, String(pageIndex), JSON.stringify(rect)]))
}
let client
try {
  fixture()
  const sourceBytes = readFileSync(source)
  const pngBytes = readFileSync(replacementPng)
  const sourceSha = sha(source)
  const pngSha = sha(replacementPng)
  if (process.platform !== 'win32') {
    writeFileSync(delayedEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command=json.loads(sys.stdin.read())
if command.get('cmd') == 'image_copy_apply' and pathlib.Path(${JSON.stringify(gateEnabled)}).exists():
    pathlib.Path(${JSON.stringify(gateReady)}).write_text('ready')
    deadline=time.monotonic()+15
    while not pathlib.Path(${JSON.stringify(gateGo)}).exists():
        if time.monotonic()>deadline: raise TimeoutError('image-copy gate timed out')
        time.sleep(.02)
reply=subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(delayedEngine, 0o700)
  }
  const transport = new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: delayedEngine } : {}) } })
  client = new Client({ name: 'wpt-image-copy-check', version: '1.0.0' })
  await client.connect(transport)
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['image_copy_targets', 'image_copy_preview', 'image_copy_apply', 'edit_copy_restore']) {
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
  const refused = async (name, args, reason) => {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${reason}: ${reply.text}`)
    return reply.text
  }
  const statusBefore = (await call('binder_status', {})).text
  await refused('image_copy_targets', { path: path.join(deniedRoot, 'outside.pdf'), pageNumber: 1 }, 'unapproved PDF')
  await refused('image_copy_targets', { path: source, pageNumber: 0 }, 'zero page number')
  const first = await success('image_copy_targets', { path: source, pageNumber: 1, targetLimit: 1 })
  assert.equal(first.sha256, sourceSha)
  assert.equal(first.pageNumber, 1)
  assert.equal(first.pageIndex, 0)
  assert(first.targetCount >= 2 && first.capped && Number.isInteger(first.nextOffset), JSON.stringify(first))
  const secondWindow = await success('image_copy_targets', { path: source, pageNumber: 1,
    expectedSha256: sourceSha.toUpperCase(), targetOffset: first.nextOffset, targetLimit: 1 })
  assert.notEqual(first.targets[0].id, secondWindow.targets[0].id)
  assert.notDeepEqual(first.targets[0].rect, secondWindow.targets[0].rect)
  const pageTwo = await success('image_copy_targets', { path: source, pageNumber: 2 })
  assert.equal(pageTwo.targetCount, 1)
  const selected = first.targets[0]
  const control = secondWindow.targets[0]
  assert.equal(selected.width, 48)
  assert.equal(selected.height, 36)
  const originalSelected = rendered(source, 0, selected.rect)
  const originalControl = rendered(source, 0, control.rect)
  const originalPageTwo = rendered(source, 1, pageTwo.targets[0].rect)

  const choice = { path: source, pageNumber: 1, targetId: selected.id,
    expectedSha256: sourceSha, replacementPath: replacementPng,
    expectedReplacementSha256: pngSha }
  await refused('image_copy_preview', { ...choice, expectedSha256: '0'.repeat(64) }, 'stale PDF')
  await refused('image_copy_preview', { ...choice, expectedReplacementSha256: '0'.repeat(64) }, 'stale PNG')
  await refused('image_copy_preview', { ...choice, replacementPath: path.join(deniedRoot, 'outside.png') }, 'unapproved PNG')
  await refused('image_copy_preview', { ...choice, replacementPath: translucentPng,
    expectedReplacementSha256: sha(translucentPng) }, 'alpha PNG')
  await refused('image_copy_preview', { ...choice, replacementPath: wrongShapePng,
    expectedReplacementSha256: sha(wrongShapePng) }, 'incompatible aspect ratio')
  const oversized = path.join(root, 'oversized.png')
  writeFileSync(oversized, '')
  truncateSync(oversized, 16 * 1024 * 1024 + 1)
  const tooLarge = await refused('image_copy_preview', { ...choice, replacementPath: oversized }, 'oversized PNG')
  assert.match(tooLarge, /supported size/i)
  const preview = await success('image_copy_preview', choice)
  assert.equal(preview.sha256, sourceSha)
  assert.equal(preview.replacementSha256, pngSha)
  assert.equal(preview.pageNumber, 1)
  assert.equal(preview.targetId, selected.id)
  assert.deepEqual(preview.rect, selected.rect)
  assert(typeof preview.before === 'string' && typeof preview.after === 'string')
  assert(Number.isInteger(preview.affectedLinks) && preview.affectedLinks >= 0)
  assert(preview.previewId)

  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'sentinel')
  const apply = { ...choice, previewId: preview.previewId, output }
  for (const [scenario, override] of [
    ['other-occurrence', { targetId: control.id }],
    ['other-page', { pageNumber: 2, targetId: pageTwo.targets[0].id }],
    ['other-image', { replacementPath: originalPng, expectedReplacementSha256: sha(originalPng) }]
  ]) {
    const destination = path.join(root, scenario + '.pdf')
    await refused('image_copy_apply', { ...apply, ...override, output: destination }, scenario)
    assert(!existsSync(destination), 'mismatched preview published a copy')
  }
  await refused('image_copy_apply', { ...apply, output: collision }, 'existing output')
  assert.equal(readFileSync(collision, 'utf8'), 'sentinel')
  await refused('image_copy_apply', { ...apply, output: source }, 'source overwrite')
  await refused('image_copy_apply', { ...apply, output: path.join(deniedRoot, 'no.pdf') }, 'unapproved output')
  const applied = await success('image_copy_apply', apply)
  assert.equal(applied.output, realpathSync(output))
  assert.equal(applied.outputSha256, sha(output))
  assert.equal(applied.sha256, sourceSha)
  assert.equal(applied.replacementSha256, pngSha)
  assert(readFileSync(source).equals(sourceBytes), 'source PDF changed')
  assert(readFileSync(replacementPng).equals(pngBytes), 'replacement PNG changed')
  const afterSelected = rendered(output, 0, selected.rect)
  const afterControl = rendered(output, 0, control.rect)
  const afterPageTwo = rendered(output, 1, pageTwo.targets[0].rect)
  assert.notDeepEqual(afterSelected.pixel, originalSelected.pixel, 'selected image did not change')
  assert.deepEqual(afterControl, originalControl, 'control placement changed')
  assert.deepEqual(afterPageTwo, originalPageTwo, 'other page changed')
  await refused('image_copy_apply', apply, 'reused output')

  const edited = await success('image_copy_targets', { path: output, pageNumber: 1 })
  assert.equal(edited.parentSha256, sourceSha)
  const restoreResult = await success('edit_copy_restore', { path: output, expectedSha256: sha(output),
    originalPath: source, output: restored })
  assert.equal(restoreResult.outputSha256, sourceSha)
  assert(readFileSync(restored).equals(sourceBytes), 'restore did not recover original bytes')

  const stalePng = path.join(root, 'stale.png')
  copyFileSync(replacementPng, stalePng)
  const stalePreview = await success('image_copy_preview', { ...choice, replacementPath: stalePng })
  writeFileSync(stalePng, readFileSync(originalPng))
  await refused('image_copy_apply', { ...choice, replacementPath: stalePng,
    expectedReplacementSha256: stalePreview.replacementSha256, previewId: stalePreview.previewId,
    output: path.join(root, 'stale-output.pdf') }, 'changed PNG after preview')

  const staleSource = path.join(root, 'stale-source.pdf')
  copyFileSync(source, staleSource)
  const staleTargets = await success('image_copy_targets', { path: staleSource, pageNumber: 1 })
  const staleChoice = { ...choice, path: staleSource, expectedSha256: staleTargets.sha256,
    targetId: staleTargets.targets[0].id }
  const staleSourcePreview = await success('image_copy_preview', staleChoice)
  appendFileSync(staleSource, '\n% changed after preview\n')
  const staleSourceOutput = path.join(root, 'stale-source-output.pdf')
  await refused('image_copy_apply', { ...staleChoice, previewId: staleSourcePreview.previewId,
    output: staleSourceOutput }, 'changed PDF after preview')
  assert(!existsSync(staleSourceOutput))

  if (process.platform !== 'win32') {
    const racePreview = await success('image_copy_preview', choice)
    const raceOutput = path.join(root, 'revoked-output.pdf')
    writeFileSync(gateEnabled, 'go')
    const pending = call('image_copy_apply', { ...choice, previewId: racePreview.previewId, output: raceOutput })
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
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))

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
      await refused('image_copy_apply', { ...choice, previewId: preview.previewId,
        output: liveOutput }, 'active live reviewer')
      assert(!existsSync(liveOutput))
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise((resolve) => liveServer.close(resolve))
    }
  }
  assert.equal((await call('binder_status', {})).text, statusBefore, 'image-copy changed binder state')
  console.log('PASS image-copy MCP: shared resource isolation, pixel aperture, hashes, permissions, collision, restore, unchanged binder')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
