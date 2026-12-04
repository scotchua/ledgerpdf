/** Headless crop-page IPC publication checks; no Electron window. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-crop-ipc-'))
const handlers = new Map()
const sender = new EventEmitter()
const event = { sender }
const source = path.join(root, 'source.pdf')
const output = path.join(root, 'cropped.pdf')
const bytes = Buffer.from('%PDF-1.7\ncrop source\n')
const sha = createHash('sha256').update(bytes).digest('hex')
const staged = Buffer.from('%PDF-1.7\nverified crop\n')
const stagedSha = createHash('sha256').update(staged).digest('hex')
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='
const info = { source_sha256: sha, page_count: 2, page_index: 0, label: 'Workpaper',
  media_box: [0, 0, 420, 640], crop_box: [10, 20, 410, 620],
  display_size: [400, 600], rotation: 0, before_png: png, privatePath: '/secret/source.pdf' }
const margins = { left: 50, top: 20, right: 12, bottom: 40 }
const plan = { source_sha256: sha, page_index: 0, margins }
const preview = { ...info, margins, new_crop_box: [60, 60, 398, 600],
  new_display_size: [338, 540], preview_id: 'a'.repeat(64), after_png: png }
let override = null
let mode = ''
let applyCalls = 0
let cancelSave = false
let pauseApply = false
let releaseApply
let applyStarted
let activeWorkingCopy = ''

try {
  const sharedBundle = path.join(root, 'geometry.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/shared/crop-page.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: sharedBundle, logLevel: 'silent' })
  const { cropPagePreviewSchema } = require(sharedBundle)
  for (const [rotation, expected] of [
    [0, [60, 60, 398, 600]], [90, [30, 70, 370, 608]],
    [180, [22, 40, 360, 580]], [270, [50, 32, 390, 570]]
  ]) {
    const display = rotation % 180 === 0 ? [400, 600] : [600, 400]
    const correct = { ...preview, rotation, new_crop_box: expected,
      display_size: display, new_display_size: [display[0] - 62, display[1] - 60] }
    assert(cropPagePreviewSchema.safeParse(correct).success)
    const swapped = [...expected]
    swapped[0] += 1
    swapped[2] += 1
    assert(!cropPagePreviewSchema.safeParse({ ...correct, new_crop_box: swapped }).success,
      'same-size crop on the wrong edge passed the contract at rotation ' + rotation)
  }
  const mainBundle = path.join(root, 'main.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/extract-pages.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mainBundle,
    external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (name, fn) => handlers.set(name, fn) },
      BrowserWindow: { fromWebContents: () => null } }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerExtractPagesIpc } = require(mainBundle)
  Module._load = originalLoad
  registerExtractPagesIpc({ assertTrusted: () => {}, hiddenDevTest: true,
    isActiveWorkingCopy: canonical => canonical === activeWorkingCopy,
    dialog: { showOpenDialog: async () => { throw Error('unexpected open dialog') },
      showSaveDialog: async () => cancelSave ? { canceled: true, filePath: '' }
        : (() => { throw Error('unexpected save dialog') })() },
    runEngine: async command => {
      if (command.cmd === 'extract_info') return { ok: true, result: {
        source_sha256: sha, page_count: 2, labels: ['Workpaper', 'Schedule'] } }
      if (command.cmd === 'crop_page_info') return { ok: true, result: override ?? info }
      if (command.cmd === 'crop_page_preview') {
        if (mode === 'raw_error') throw Error('EACCES /private/client/source.pdf')
        return { ok: true, result: override ?? preview }
      }
      if (command.cmd === 'crop_page_apply') {
        applyCalls++
        await writeFile(command.output_path, staged)
        if (applyStarted) applyStarted()
        if (pauseApply) await new Promise(resolve => { releaseApply = resolve })
        return { ok: true, result: override ?? {
          ...preview, before_png: undefined, after_png: undefined,
          output_path: command.output_path,
          output_sha256: mode === 'bad_digest' ? 'b'.repeat(64) : stagedSha } }
      }
      throw Error(`unexpected ${command.cmd}`)
    } })
  const call = (name, ...args) => handlers.get(name)(event, ...args)
  const choose = async () => (await call('extractPages:open', 'crop')).sourceId
  const stageNames = async () => (await readdir(root)).filter(name => name.startsWith('.ledgerpdf-edit-copy-'))

  await writeFile(source, bytes)
  process.env.WPT_DEV_CROP_SOURCE = source
  process.env.WPT_DEV_CROP_SAVE = output
  const working = path.join(root, '.binder.wpt-working.pdf')
  await writeFile(working, bytes)
  activeWorkingCopy = await realpath(working)
  process.env.WPT_DEV_CROP_SOURCE = working
  await assert.rejects(call('extractPages:open', 'crop'), /binder working copy/)
  activeWorkingCopy = ''
  const privateStage = path.join(root, '.ledgerpdf-edit-copy-test')
  await mkdir(privateStage)
  const privateDraft = path.join(privateStage, 'draft.pdf')
  await writeFile(privateDraft, bytes)
  process.env.WPT_DEV_CROP_SOURCE = privateDraft
  await assert.rejects(call('extractPages:open', 'crop'), /temporary draft/)
  await rm(privateStage, { recursive: true })
  process.env.WPT_DEV_CROP_SOURCE = source
  let id = await choose()
  const inspected = await call('cropPage:info', id, 0)
  assert.equal(inspected.page_index, 0)
  assert.equal('privatePath' in inspected, false, 'native path escaped to renderer')
  assert.equal(inspected.before_png, png)
  assert.equal('privatePath' in await call('cropPage:preview', id, plan), false)
  await assert.rejects(call('cropPage:save', id,
    { ...plan, margins: { ...margins, left: 51 } }, preview.preview_id), /exact crop/)
  delete process.env.WPT_DEV_CROP_SAVE
  cancelSave = true
  assert.equal(await call('cropPage:save', id, plan, preview.preview_id), null)
  cancelSave = false
  process.env.WPT_DEV_CROP_SAVE = output
  assert.deepEqual(await call('cropPage:save', id, plan, preview.preview_id),
    { output, outputSha256: stagedSha })
  assert.deepEqual(await readFile(source), bytes)
  assert.deepEqual(await readFile(output), staged)
  assert.deepEqual(await stageNames(), [])
  await rm(output)

  id = await choose()
  await call('cropPage:info', id, 0)
  override = { ...preview, new_display_size: [340, 540] }
  await assert.rejects(call('cropPage:preview', id, plan), /does not match/)
  override = null
  await call('cropPage:preview', id, plan)
  await writeFile(output, 'already exists')
  await assert.rejects(call('cropPage:save', id, plan, preview.preview_id), /already exists/)
  assert.equal(applyCalls, 1, 'existing output reached native crop apply')
  await rm(output)
  process.env.WPT_DEV_CROP_SAVE = source
  await assert.rejects(call('cropPage:save', id, plan, preview.preview_id), /new PDF filename/)
  process.env.WPT_DEV_CROP_SAVE = output

  id = await choose()
  await call('cropPage:info', id, 0)
  mode = 'raw_error'
  await assert.rejects(call('cropPage:preview', id, plan), error =>
    !error.message.includes('/private/client/source.pdf'), 'raw native path leaked')
  mode = ''
  await call('cropPage:preview', id, plan)
  mode = 'bad_digest'
  await assert.rejects(call('cropPage:save', id, plan, preview.preview_id), /prepared safely/)
  assert.deepEqual(await stageNames(), [], 'bad digest left a private stage')
  mode = ''

  id = await choose()
  await call('cropPage:info', id, 0)
  await call('cropPage:preview', id, plan)
  pauseApply = true
  const started = new Promise(resolve => { applyStarted = resolve })
  const changed = call('cropPage:save', id, plan, preview.preview_id)
  await started
  await writeFile(source, Buffer.from('%PDF-1.7\nchanged during generation\n'))
  releaseApply()
  await assert.rejects(changed, /PDF changed/)
  assert.deepEqual(await stageNames(), [], 'source change left a private stage')
  assert.equal(await readdir(root).then(names => names.includes('cropped.pdf')), false)
  pauseApply = false; releaseApply = null; applyStarted = null
  await writeFile(source, bytes)

  id = await choose()
  await call('cropPage:info', id, 0)
  await call('cropPage:preview', id, plan)
  pauseApply = true
  const startedAgain = new Promise(resolve => { applyStarted = resolve })
  const destroyed = call('cropPage:save', id, plan, preview.preview_id)
  await startedAgain
  sender.emit('render-process-gone')
  releaseApply()
  await assert.rejects(destroyed, /selection changed/)
  assert.deepEqual(await stageNames(), [], 'destroyed sender left a private stage')
  assert.equal(await readdir(root).then(names => names.includes('cropped.pdf')), false)
  pauseApply = false

  console.log('PASS crop-page IPC pin/stage/source/shape checks')
} finally {
  delete process.env.WPT_DEV_CROP_SOURCE
  delete process.env.WPT_DEV_CROP_SAVE
  await rm(root, { recursive: true, force: true })
}
