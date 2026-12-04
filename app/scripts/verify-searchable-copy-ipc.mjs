/** Headless searchable-copy IPC grant, pin and publication checks. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-searchable-ipc-'))
const source = path.join(root, 'scan.pdf')
const output = path.join(root, 'searchable.pdf')
const bytes = Buffer.from('%PDF-1.7\nsource scan\n')
const sha = createHash('sha256').update(bytes).digest('hex')
const prepared = Buffer.from('%PDF-1.7\nsearchable copy\n')
const preparedSha = createHash('sha256').update(prepared).digest('hex')
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='
const info = { source_sha256: sha, page_count: 2, labels: ['Invoice', 'Control'] }
const preview = { ...info, page_index: 0, label: 'Invoice', backend: 'tesseract',
  words: [{ text: '8,175.00', confidence: 87, rect: [0.2, 0.3, 0.4, 0.34] }],
  word_count: 1, confidence_floor: 40, preview_id: 'a'.repeat(64),
  before_png: png, after_png: png, privatePath: '/client/secret.pdf' }
const handlers = new Map()
const sender = new EventEmitter()
const event = { sender }
let override = null
let failure = ''
let pauseApply = false
let applyStarted
let releaseApply
let applyCalls = 0
let cancelSave = false

try {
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
    dialog: { showOpenDialog: async () => { throw Error('unexpected open dialog') },
      showSaveDialog: async () => cancelSave ? { canceled: true, filePath: '' }
        : (() => { throw Error('unexpected save dialog') })() },
    runEngine: async command => {
      if (command.cmd === 'searchable_copy_info') return { ok: true, result: info }
      if (command.cmd === 'searchable_copy_preview') {
        if (failure === 'native') throw Error('EACCES /client/secret.pdf')
        return { ok: true, result: override ?? preview }
      }
      if (command.cmd === 'searchable_copy_apply') {
        applyCalls++
        await writeFile(command.output_path, prepared)
        if (applyStarted) applyStarted()
        if (pauseApply) await new Promise(resolve => { releaseApply = resolve })
        return { ok: true, result: override ?? {
          source_sha256: sha, page_count: 2, page_index: 0, label: 'Invoice',
          backend: 'tesseract', word_count: 1, confidence_floor: 40,
          preview_id: preview.preview_id, output_path: command.output_path,
          output_sha256: failure === 'digest' ? 'b'.repeat(64) : preparedSha } }
      }
      throw Error(`unexpected native command ${command.cmd}`)
    } })
  const call = (name, ...args) => handlers.get(name)(event, ...args)
  const choose = async () => (await call('extractPages:open', 'searchable')).sourceId
  const stageNames = async () => (await readdir(root)).filter(name => name.startsWith('.ledgerpdf-edit-copy-'))
  await writeFile(source, bytes)
  process.env.WPT_DEV_SEARCHABLE_SOURCE = source
  process.env.WPT_DEV_SEARCHABLE_SAVE = output

  let id = await choose()
  await assert.rejects(call('searchableCopy:preview', id, 2), /physical page/)
  await assert.rejects(call('searchableCopy:preview', id, 0, 'remote-api'), /on-device/)
  const shown = await call('searchableCopy:preview', id, 0)
  assert.equal(shown.backend, 'tesseract')
  assert.equal('privatePath' in shown, false, 'private native path reached renderer')
  await assert.rejects(call('searchableCopy:save', id, 1, shown.preview_id), /exact scanned page/)
  delete process.env.WPT_DEV_SEARCHABLE_SAVE
  cancelSave = true
  assert.equal(await call('searchableCopy:save', id, 0, shown.preview_id), null)
  cancelSave = false
  process.env.WPT_DEV_SEARCHABLE_SAVE = output
  assert.deepEqual(await call('searchableCopy:save', id, 0, shown.preview_id),
    { output, outputSha256: preparedSha })
  assert.deepEqual(await readFile(source), bytes)
  assert.deepEqual(await readFile(output), prepared)
  assert.deepEqual(await stageNames(), [])
  await rm(output)

  id = await choose()
  override = { ...preview, page_index: 1 }
  await assert.rejects(call('searchableCopy:preview', id, 0), /could not be verified/)
  override = { ...preview, words: [{ ...preview.words[0], confidence: 101 }] }
  await assert.rejects(call('searchableCopy:preview', id, 0), /could not be verified/)
  override = null
  failure = 'native'
  await assert.rejects(call('searchableCopy:preview', id, 0), error =>
    !error.message.includes('/client/secret.pdf'), 'native path leaked')
  failure = ''
  await call('searchableCopy:preview', id, 0)
  await writeFile(output, 'already exists')
  await assert.rejects(call('searchableCopy:save', id, 0, shown.preview_id), /already exists/)
  assert.equal(applyCalls, 1, 'existing output reached native apply')
  await rm(output)
  failure = 'digest'
  await assert.rejects(call('searchableCopy:save', id, 0, shown.preview_id), /prepared safely/)
  assert.deepEqual(await stageNames(), [])
  failure = ''

  id = await choose()
  await call('searchableCopy:preview', id, 0)
  pauseApply = true
  const started = new Promise(resolve => { applyStarted = resolve })
  const saving = call('searchableCopy:save', id, 0, shown.preview_id)
  await started
  await writeFile(source, Buffer.from('%PDF-1.7\nchanged during OCR\n'))
  releaseApply()
  await assert.rejects(saving, /PDF changed/)
  assert.deepEqual(await stageNames(), [])
  assert.equal(await readdir(root).then(names => names.includes('searchable.pdf')), false)
  await writeFile(source, bytes)
  pauseApply = false; applyStarted = null; releaseApply = null

  id = await choose()
  await call('searchableCopy:preview', id, 0)
  pauseApply = true
  const startedAgain = new Promise(resolve => { applyStarted = resolve })
  const destroyed = call('searchableCopy:save', id, 0, shown.preview_id)
  await startedAgain
  sender.emit('render-process-gone')
  releaseApply()
  await assert.rejects(destroyed, /selection changed/)
  assert.deepEqual(await stageNames(), [])

  // When the main process disables development hooks, both dialogs must still
  // be used even with the scripted source and save environment populated.
  let opens = 0, saves = 0
  registerExtractPagesIpc({ assertTrusted: () => {}, hiddenDevTest: false,
    dialog: { showOpenDialog: async () => { opens++; return { canceled: false, filePaths: [source] } },
      showSaveDialog: async () => { saves++; return { canceled: true, filePath: '' } } },
    runEngine: async command => ({ ok: true, result: command.cmd === 'searchable_copy_info'
      ? info : command.cmd === 'searchable_copy_preview' ? preview : assert.fail('unexpected file write') }) })
  id = await choose()
  const fromDialog = await call('searchableCopy:preview', id, 0)
  assert.equal(await call('searchableCopy:save', id, 0, fromDialog.preview_id), null)
  assert.deepEqual([opens, saves], [1, 1])
  assert.equal(await readdir(root).then(names => names.includes('searchable.pdf')), false)
  console.log('PASS searchable-copy IPC grant/pin/shape/stage/source checks')
} finally {
  delete process.env.WPT_DEV_SEARCHABLE_SOURCE
  delete process.env.WPT_DEV_SEARCHABLE_SAVE
  await rm(root, { recursive: true, force: true })
}
