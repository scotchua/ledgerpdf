/** Headless redaction grant, pin and publication checks; no Electron window. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-redaction-ipc-'))
const handlers = new Map()
const sender = new EventEmitter()
sender.isDestroyed = () => false
const event = { sender }
const source = path.join(root, 'source.pdf')
const other = path.join(root, 'other.pdf')
const output = path.join(root, 'redacted.pdf')
const bytes = Buffer.from('%PDF-1.7\nredaction source\n')
const sha = createHash('sha256').update(bytes).digest('hex')
const savedBytes = Buffer.from('%PDF-1.7\nimage only redacted\n')
const savedSha = createHash('sha256').update(savedBytes).digest('hex')
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='
const info = { source_sha256: sha, page_count: 2, labels: ['Rotated', 'Control'], raster_dpi: 144 }
const page = { ...info, page_index: 0, label: 'Rotated', width_pixels: 100,
  height_pixels: 100, before_png: png, privatePath: '/private/client/source.pdf' }
const rect = [0.1, 0.2, 0.4, 0.5]
const preview = { source_sha256: sha, page_count: 2, page_index: 0, label: 'Rotated',
  width_pixels: 100, height_pixels: 100, raster_dpi: 144, rect,
  mask_pixels: [10, 20, 40, 50], preview_id: 'a'.repeat(64),
  before_png: png, after_png: png, privatePath: '/private/client/source.pdf' }
let mode = ''
let applyCalls = 0
let pausePreview = false
let releasePreview
let previewStarted
let pauseApply = false
let releaseApply
let applyStarted
let destroyed = false

try {
  await writeFile(source, bytes)
  await writeFile(other, bytes)
  const bundle = path.join(root, 'main.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/extract-pages.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: bundle,
    external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (name, fn) => handlers.set(name, fn) },
      BrowserWindow: { fromWebContents: () => null } }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerExtractPagesIpc } = require(bundle)
  Module._load = originalLoad
  registerExtractPagesIpc({ assertTrusted: () => {}, hiddenDevTest: true,
    dialog: { showOpenDialog: async () => { throw Error('unexpected picker') },
      showSaveDialog: async () => { throw Error('unexpected save dialog') } },
    runEngine: async command => {
      if (command.cmd === 'redaction_copy_info') {
        if (mode === 'raw_error') throw Error('EACCES /private/client/source.pdf')
        return { ok: true, result: command.page_index === undefined ? info : { ...page, page_index: command.page_index, label: info.labels[command.page_index] } }
      }
      if (command.cmd === 'extract_info') return { ok: true, result: {
        source_sha256: sha, page_count: 2, labels: info.labels } }
      if (command.cmd === 'redaction_batch_preview' || command.cmd === 'redaction_batch_apply') {
        const parsedAreas = command.areas.map(area => ({ ...area, mask_pixels: area.rect.map((v, i) =>
          i < 2 ? Math.floor(v * 100) : Math.ceil(v * 100)) }))
        const fields = { ...info, batch_id: 'b'.repeat(64), areas: parsedAreas }
        if (command.cmd === 'redaction_batch_preview') {
          return { ok: true, result: { ...fields, page_index: command.page_index,
            label: info.labels[command.page_index], width_pixels: 100, height_pixels: 100,
            before_png: png, after_png: png, page_preview_id: String(command.page_index).repeat(64) } }
        }
        assert.deepEqual(command.reviewed_pages.map(item => item.page_index).sort(), [0, 1])
        await writeFile(command.output_path, savedBytes)
        return { ok: true, result: { ...fields, output_path: command.output_path, output_sha256: savedSha,
          verified_page_count: 2, verified_pages: [...command.reviewed_pages].sort((a,b) => a.page_index - b.page_index) } }
      }
      if (command.cmd === 'redaction_copy_preview') {
        if (previewStarted) previewStarted()
        if (pausePreview) await new Promise(resolve => { releasePreview = resolve })
        return { ok: true, result: mode === 'wrong_rect' ? { ...preview, rect: [0.2, 0.2, 0.4, 0.5] } : preview }
      }
      if (command.cmd === 'redaction_copy_apply') {
        applyCalls++
        await writeFile(command.output_path, savedBytes)
        if (applyStarted) applyStarted()
        if (pauseApply) await new Promise(resolve => { releaseApply = resolve })
        return { ok: true, result: { ...preview, before_png: undefined, after_png: undefined,
          output_path: command.output_path,
          output_sha256: mode === 'bad_digest' ? 'b'.repeat(64) : savedSha } }
      }
      throw Error('unexpected native command ' + command.cmd)
    } })
  const call = (name, ...args) => handlers.get(name)(event, ...args)
  const choose = async (file = source, operation = 'redact') => {
    process.env.WPT_DEV_REDACTION_SOURCE = file
    process.env.WPT_DEV_CROP_SOURCE = file
    return (await call('extractPages:open', operation)).sourceId
  }
  const stages = async () => (await readdir(root)).filter(name => name.startsWith('.ledgerpdf-edit-copy-'))
  process.env.WPT_DEV_REDACTION_SAVE = output

  await assert.rejects(call('redactionCopy:page', 'unguarded', 0), /Choose the saved PDF again/)
  const cropId = await choose(source, 'crop')
  await assert.rejects(call('redactionCopy:page', cropId, 0), /Choose the saved PDF again/)
  const id = await choose()
  await assert.rejects(call('cropPage:info', id, 0), /Choose the saved PDF again/)
  await assert.rejects(call('redactionCopy:save', id, preview.preview_id), /Preview the selected redaction/)
  await assert.rejects(call('redactionCopy:preview', id, 0, rect), /Load the original page/)
  await assert.rejects(call('redactionCopy:page', id, 2), /physical page/)
  const inspected = await call('redactionCopy:page', id, 0)
  assert.equal(inspected.before_png, png)
  assert.equal('privatePath' in inspected, false)
  await assert.rejects(call('redactionCopy:preview', id, 1, rect), /original page/)
  await assert.rejects(call('redactionCopy:preview', id, 0, [0, 0, 0, 1]), /positive width/)
  assert.equal('privatePath' in await call('redactionCopy:preview', id, 0, rect), false)
  await call('extractPages:invalidate', id)
  await assert.rejects(call('redactionCopy:save', id, preview.preview_id), /Preview the selected redaction/)
  await call('redactionCopy:preview', id, 0, rect)
  await assert.rejects(call('redactionCopy:save', id, 'wrong'), /Preview the selected redaction/)
  await writeFile(output, 'already exists')
  await assert.rejects(call('redactionCopy:save', id, preview.preview_id), /already exists/)
  assert.equal(applyCalls, 0, 'output collision reached native apply')
  await rm(output)
  process.env.WPT_DEV_REDACTION_SAVE = source
  await assert.rejects(call('redactionCopy:save', id, preview.preview_id), /new PDF filename/)
  process.env.WPT_DEV_REDACTION_SAVE = output
  assert.deepEqual(await call('redactionCopy:save', id, preview.preview_id),
    { output, outputSha256: savedSha })
  assert.deepEqual(await readFile(source), bytes)
  assert.deepEqual(await readFile(output), savedBytes)
  assert.deepEqual(await stages(), [])
  await rm(output)

  const batchSource = await choose()
  const areas = [0, 1].map(page_index => ({ page_index, rect }))
  await call('redactionCopy:page', batchSource, 0)
  const first = await call('redactionBatch:preview', batchSource, areas, 0)
  const batchId = first.batch_id
  const saveBatch = () => call('redactionBatch:save', batchSource, batchId)
  const review = (preview) => call('redactionBatch:review', batchSource, preview.batch_id,
    preview.page_index, preview.page_preview_id)
  await assert.rejects(saveBatch(), /Review every affected/)
  await review(first)
  await call('redactionCopy:page', batchSource, 1)
  const second = await call('redactionBatch:preview', batchSource, areas, 1)
  await assert.rejects(review(first), /Preview this physical page/)
  await assert.rejects(saveBatch(), /Review every affected/)
  await review(second)
  await call('extractPages:invalidate', batchSource)
  await assert.rejects(saveBatch(), /Review every affected/)
  await assert.rejects(review(second), /Preview this physical page/)
  await review(await call('redactionBatch:preview', batchSource, areas, 1))
  await assert.rejects(saveBatch(), /Review every affected/)
  await call('redactionCopy:page', batchSource, 0)
  await review(await call('redactionBatch:preview', batchSource, areas, 0))
  assert.deepEqual(await saveBatch(), { output, outputSha256: savedSha })
  assert.deepEqual(await readFile(output), savedBytes)
  await rm(output)
  await assert.rejects(saveBatch(), /Review every affected/)

  const old = await choose()
  await call('redactionCopy:page', old, 0)
  await call('redactionCopy:preview', old, 0, rect)
  const next = await choose(other)
  assert.notEqual(old, next)
  await assert.rejects(call('redactionCopy:save', old, preview.preview_id), /Choose the saved PDF again/)
  await assert.rejects(call('redactionCopy:page', old, 0), /Choose the saved PDF again/)
  await call('redactionCopy:page', next, 0)
  mode = 'wrong_rect'
  await assert.rejects(call('redactionCopy:preview', next, 0, rect), /could not be verified/)
  mode = ''
  pausePreview = true
  const started = new Promise(resolve => { previewStarted = resolve })
  const late = call('redactionCopy:preview', next, 0, rect)
  await started
  await call('extractPages:invalidate', next)
  releasePreview()
  await assert.rejects(late, /selected redaction changed/)
  pausePreview = false; previewStarted = null
  await call('redactionCopy:preview', next, 0, rect)
  mode = 'bad_digest'
  await assert.rejects(call('redactionCopy:save', next, preview.preview_id), /could not be verified|prepared safely/)
  assert.deepEqual(await stages(), [], 'bad digest left private stage')
  mode = ''

  const changedId = await choose()
  await call('redactionCopy:page', changedId, 0)
  await call('redactionCopy:preview', changedId, 0, rect)
  pauseApply = true
  const applying = new Promise(resolve => { applyStarted = resolve })
  const lateSave = call('redactionCopy:save', changedId, preview.preview_id)
  await applying
  await writeFile(source, Buffer.from('%PDF-1.7\nchanged during render\n'))
  releaseApply()
  await assert.rejects(lateSave, /PDF changed/)
  assert.deepEqual(await stages(), [], 'changed source left private stage')
  assert.equal((await readdir(root)).includes('redacted.pdf'), false)
  pauseApply = false; applyStarted = null
  await writeFile(source, bytes)

  const destroyedId = await choose()
  await call('redactionCopy:page', destroyedId, 0)
  await call('redactionCopy:preview', destroyedId, 0, rect)
  pauseApply = true
  const applyingAgain = new Promise(resolve => { applyStarted = resolve })
  const deadSave = call('redactionCopy:save', destroyedId, preview.preview_id)
  await applyingAgain
  destroyed = true
  sender.isDestroyed = () => destroyed
  sender.emit('render-process-gone')
  releaseApply()
  await assert.rejects(deadSave, /source changed|selection changed/)
  assert.deepEqual(await stages(), [], 'destroyed sender left private stage')
  assert.equal((await readdir(root)).includes('redacted.pdf'), false)
  mode = 'raw_error'
  await assert.rejects(call('extractPages:open', 'redact'), error =>
    !error.message.includes('/private/client/source.pdf'))
  console.log('PASS redaction IPC grant/mode/page/rectangle/pin/stage/revocation checks')
} finally {
  delete process.env.WPT_DEV_REDACTION_SOURCE
  delete process.env.WPT_DEV_REDACTION_SAVE
  delete process.env.WPT_DEV_CROP_SOURCE
  await rm(root, { recursive: true, force: true })
}
