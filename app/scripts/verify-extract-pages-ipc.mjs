/** Headless main IPC and ordered-page contract checks; no Electron window. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { rmSync } from 'node:fs'
import { mkdtemp, readFile, readdir, rename, rm, truncate, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-extract-ipc-'))
const handlers = new Map()
const sender = new EventEmitter()
const event = { sender }
let sha = 'a'.repeat(64)
const stagedBytes = Buffer.from('%PDF-1.7\nprepared extraction\n')
const outputSha = createHash('sha256').update(stagedBytes).digest('hex')
const labels = ['Front', 'Schedule B', 'iii']
const info = { source_sha256: sha, page_count: 3, labels,
  privatePath: '/secret/source.pdf' }
const source = path.join(root, 'source.pdf')
const output = path.join(root, 'selected.pdf')
let replyOverride = null
let mode = ''
let applyCalls = 0
let canceled = false
let releaseApply = null
let applyStarted = null
let pauseApply = false
let failCleanup = false
const failedStageDirs = []

try {
  const mainBundle = path.join(root, 'extract-main.cjs')
  const sharedBundle = path.join(root, 'extract-shared.cjs')
  await Promise.all([
    build({ entryPoints: [fileURLToPath(new URL('../src/main/extract-pages.ts', import.meta.url))],
      bundle: true, platform: 'node', format: 'cjs', outfile: mainBundle,
      external: ['electron'], logLevel: 'silent' }),
    build({ entryPoints: [fileURLToPath(new URL('../src/shared/extract-pages.ts', import.meta.url))],
      bundle: true, platform: 'node', format: 'cjs', outfile: sharedBundle, logLevel: 'silent' })
  ])
  const shared = require(sharedBundle)
  assert.deepEqual(shared.parseExtractRange('3, 1-2', 3), [2, 0, 1])
  assert.throws(() => shared.parseExtractRange('1, 1', 3), /distinct/)
  assert.throws(() => shared.parseExtractRange('3-1', 3), /ascending/)
  assert.throws(() => shared.parseExtractRange('4', 3), /within/)
  assert.equal(shared.extractInfoSchema.safeParse(info).success, true)
  assert.equal(shared.extractPreviewSchema.safeParse({ source_sha256: sha, page_count: 3,
    page_indices: [1], labels: ['Schedule B'], preview_id: 'one',
    omitted_bookmarks: 0, omitted_links: 0 }).success, true,
  'a selected subset was incorrectly required to have every source label')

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
    removeStage: directory => {
      if (failCleanup) {
        failedStageDirs.push(directory)
        throw Object.assign(new Error('EPERM private staging path'), { code: 'EPERM' })
      }
      rmSync(directory, { recursive: true, force: true })
    },
    dialog: { showOpenDialog: async () => { throw Error('unexpected dialog') },
      showSaveDialog: async () => canceled ? { canceled: true, filePath: '' } : (() => { throw Error('unexpected dialog') })() },
    runEngine: async command => {
      if (command.cmd === 'extract_info') {
        if (mode === 'raw_info_error') throw Error('EACCES /private/customer/source.pdf')
        if (mode === 'info_removed') await rm(source)
        return { ok: true, result: replyOverride ?? info }
      }
      if (command.cmd === 'extract_preview' || command.cmd === 'extract_apply') {
        if (command.cmd === 'extract_apply') ++applyCalls
        if (mode === 'stale') return { ok: false, error: 'EXTRACT_SOURCE_CHANGED: source changed' }
        if (command.cmd === 'extract_apply') {
          await writeFile(command.output_path, stagedBytes)
          if (applyStarted) applyStarted()
          if (pauseApply) await new Promise(resolve => { releaseApply = resolve })
        }
        const result = { source_sha256: sha, page_count: 3,
          page_indices: command.page_indices, labels: command.page_indices.map(index => labels[index]),
          preview_id: 'token-123', omitted_bookmarks: 1, omitted_links: 2,
          privatePath: '/secret/source.pdf' }
        if (command.cmd === 'extract_apply') {
          result.output_path = command.output_path
          result.output_sha256 = mode === 'bad_digest' ? 'c'.repeat(64) : outputSha
        }
        return { ok: true, result: replyOverride ?? result }
      }
      throw Error('unexpected command')
    } })
  const call = (name, ...args) => handlers.get(`extractPages:${name}`)(event, ...args)
  const choose = async () => {
    process.env.WPT_DEV_EXTRACT_SOURCE = source
    return (await call('open')).sourceId
  }
  await writeFile(source, '%PDF-1.7\n')
  sha = createHash('sha256').update('%PDF-1.7\n').digest('hex')
  info.source_sha256 = sha
  process.env.WPT_DEV_EXTRACT_SAVE = output

  let id = await choose()
  const selected = await call('open')
  assert.equal('privatePath' in selected, false, 'native source path escaped to renderer')
  id = selected.sourceId
  const one = { source_sha256: sha, page_indices: [1] }
  const sections = [
    { section_id: 'b'.repeat(64), title: 'Receipts', ordinal: 1, first_page: 1, last_page: 1 },
    { section_id: 'c'.repeat(64), title: 'Receipts', ordinal: 2, first_page: 2, last_page: 3 }
  ]
  info.bookmark_sections = sections
  info.bookmark_sections_status = 'available'
  assert.equal(shared.extractInfoSchema.parse({ ...info,
    bookmark_sections: [sections[0], { ...sections[1], first_page: 1 }] }).bookmark_sections_status, 'ambiguous')
  id = await choose()
  const sectionPlan = { source_sha256: sha, page_indices: [1, 2], section_id: sections[1].section_id }
  const sectionPreview = await call('preview', id, sectionPlan)
  assert.deepEqual(sectionPreview.labels, ['Schedule B', 'iii'])
  await assert.rejects(call('preview', id, { ...sectionPlan, page_indices: [2] }), /do not match/)
  await assert.rejects(call('preview', id, { ...sectionPlan, section_id: 'f'.repeat(64) }), /current PDF/)
  await assert.rejects(call('save', id, { ...sectionPlan, section_id: undefined }, sectionPreview.preview_id),
    /exact page order/, 'a manual plan reused a section-specific preview')
  const onePreview = await call('preview', id, one)
  assert.deepEqual(onePreview.labels, ['Schedule B'])
  assert.equal('privatePath' in onePreview, false)
  await assert.rejects(call('save', id, { source_sha256: sha, page_indices: [0] }, onePreview.preview_id),
    /exact page order/, 'changed page plan reused a preview pin')
  delete process.env.WPT_DEV_EXTRACT_SAVE
  canceled = true
  assert.equal(await call('save', id, one, onePreview.preview_id), null)
  canceled = false
  process.env.WPT_DEV_EXTRACT_SAVE = output
  assert.deepEqual(await call('save', id, one, onePreview.preview_id),
    { output, outputSha256: outputSha }, 'save cancel lost the exact preview')
  assert.deepEqual(await readdir(root).then(names => names.filter(name => name.startsWith('.ledgerpdf-edit-copy-'))), [],
    'private stage remained after successful publication')
  await assert.rejects(call('save', id, one, onePreview.preview_id), /exact page order/)

  const reorder = { source_sha256: sha, page_indices: [2, 0, 1] }
  id = await choose()
  await call('preview', id, reorder)
  await writeFile(output, 'already exists')
  await assert.rejects(call('save', id, reorder, 'token-123'), /already exists/)
  assert.equal(applyCalls, 1, 'existing destination reached native apply')
  await rm(output)
  process.env.WPT_DEV_EXTRACT_SAVE = source
  await assert.rejects(call('save', id, reorder, 'token-123'), /new PDF filename/)
  assert.equal(applyCalls, 1, 'same-source destination reached native apply')
  process.env.WPT_DEV_EXTRACT_SAVE = output

  id = await choose()
  replyOverride = { source_sha256: sha, page_count: 3, page_indices: [1],
    labels: ['wrong label'], preview_id: 'token-123', omitted_bookmarks: 0, omitted_links: 0 }
  await assert.rejects(call('preview', id, one), /does not match/,
    'mismatched native selected label escaped to renderer')
  replyOverride = null
  await call('preview', id, one)
  mode = 'stale'
  await assert.rejects(call('save', id, one, 'token-123'), /PDF changed/)
  mode = ''
  await assert.rejects(call('save', id, one, 'token-123'), /exact page order/)

  id = await choose()
  await call('preview', id, one)
  const replacement = path.join(root, 'replacement.pdf')
  await writeFile(replacement, '%PDF-1.7\nnew inode\n')
  await rename(replacement, source)
  await assert.rejects(call('save', id, one, 'token-123'), /Choose the saved PDF again/)

  await writeFile(source, '%PDF-1.7\n')
  id = await choose()
  sender.emit('did-navigate')
  await assert.rejects(call('preview', id, one), /Choose the saved PDF again/)
  const huge = path.join(root, 'huge.pdf')
  await writeFile(huge, '%PDF-1.7\n')
  await truncate(huge, 128 * 1024 * 1024 + 1)
  process.env.WPT_DEV_EXTRACT_SOURCE = huge
  await assert.rejects(call('open'), /128 MiB/)
  process.env.WPT_DEV_EXTRACT_SOURCE = source
  mode = 'raw_info_error'
  await assert.rejects(call('open'), error => !error.message.includes('/private/customer/source.pdf'))
  mode = 'info_removed'
  await assert.rejects(call('open'), error =>
    error.message.includes('Choose it again') && !error.message.includes(root),
  'a vanished source after native info leaked its absolute path')
  await writeFile(source, '%PDF-1.7\n')
  mode = ''
  id = await choose()
  await call('preview', id, one)
  process.env.WPT_DEV_EXTRACT_SAVE = path.join(root, 'missing-folder', 'selected.pdf')
  await assert.rejects(call('save', id, one, 'token-123'), error =>
    error.message.includes('prepared safely') && !error.message.includes(root),
  'private-stage failure leaked its absolute destination path')
  process.env.WPT_DEV_EXTRACT_SAVE = output
  id = await choose()
  await call('preview', id, one)
  mode = 'bad_digest'
  await assert.rejects(call('save', id, one, 'token-123'), /prepared safely/,
    'a mismatched reported digest published staged bytes')
  assert.deepEqual(await readdir(root).then(names => names.filter(name => name.startsWith('.ledgerpdf-edit-copy-'))), [],
    'mismatched digest left a private stage')
  mode = ''

  id = await choose()
  await call('preview', id, one)
  pauseApply = true
  const started = new Promise(resolve => { applyStarted = resolve })
  const sourceChangedSave = call('save', id, one, 'token-123')
  await started
  await writeFile(source, '%PDF-1.7\nchanged during generation\n')
  releaseApply()
  await assert.rejects(sourceChangedSave, /PDF changed/)
  assert.deepEqual(await readdir(root).then(names => names.filter(name => name.startsWith('.ledgerpdf-edit-copy-'))), [],
    'source change left a private stage')
  pauseApply = false; releaseApply = null; applyStarted = null
  await writeFile(source, '%PDF-1.7\n')

  id = await choose()
  await call('preview', id, one)
  pauseApply = true
  const startedAgain = new Promise(resolve => { applyStarted = resolve })
  const destroyedSave = call('save', id, one, 'token-123')
  await startedAgain
  sender.emit('render-process-gone')
  releaseApply()
  await assert.rejects(destroyedSave, /selection changed/)
  assert.deepEqual(await readdir(root).then(names => names.filter(name => name.startsWith('.ledgerpdf-edit-copy-'))), [],
    'sender teardown left a private stage')
  pauseApply = false; releaseApply = null; applyStarted = null
  assert.equal((await readdir(root)).includes('selected.pdf'), false, 'obsolete apply published a PDF')
  pauseApply = false; releaseApply = null; applyStarted = null

  id = await choose()
  await call('preview', id, one)
  const warningOutput = path.join(root, 'saved-despite-cleanup.pdf')
  process.env.WPT_DEV_EXTRACT_SAVE = warningOutput
  failCleanup = true
  const savedWithWarning = await call('save', id, one, 'token-123')
  assert.deepEqual(savedWithWarning, { output: warningOutput, outputSha256: outputSha,
    cleanupIncomplete: true }, 'a failed cleanup obscured a successfully published PDF')
  assert.equal(createHash('sha256').update(await readFile(warningOutput)).digest('hex'),
    outputSha, 'cleanup warning reported success without a published PDF')
  assert(!JSON.stringify(savedWithWarning).includes('.ledgerpdf-edit-copy-'),
    'cleanup warning leaked the private stage path')
  await assert.rejects(call('save', id, one, 'token-123'), /exact page order/,
    'a successful publication left its preview reusable')

  id = await choose()
  await call('preview', id, one)
  const failureOutput = path.join(root, 'failed-cleanup.pdf')
  process.env.WPT_DEV_EXTRACT_SAVE = failureOutput
  mode = 'bad_digest'
  await assert.rejects(call('save', id, one, 'token-123'), error =>
    error.message.includes('prepared safely') && !error.message.includes('private staging path'),
  'cleanup failure hid the original digest refusal')
  assert.equal((await readdir(root)).includes('failed-cleanup.pdf'), false)
  mode = ''; failCleanup = false
  for (const directory of failedStageDirs) await rm(directory, { recursive: true, force: true })
  console.log('PASS extract IPC: ordered pages, private stage, digest, delayed source/sender races')
} finally {
  delete process.env.WPT_DEV_EXTRACT_SOURCE
  delete process.env.WPT_DEV_EXTRACT_SAVE
  await rm(root, { recursive: true, force: true })
}
