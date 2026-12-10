/** Headless form-author IPC checks; trusted IPC and the engine are mocked, no Electron window. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { existsSync, realpathSync, rmSync } from 'node:fs'
import { link, mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { deflateSync } from 'node:zlib'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-form-author-ipc-'))
const ENV = ['WPT_DEV_FORM_AUTHOR_SOURCE', 'WPT_DEV_FORM_AUTHOR_SAVE']

// ---- synthetic fixtures (no client data) ---------------------------------------------
const table = Array.from({ length: 256 }, (_, n) => {
  let c = n
  for (let k = 0; k < 8; ++k) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
const crc32 = buffer => {
  let c = 0xffffffff
  for (const byte of buffer) c = table[(c ^ byte) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
const chunk = (type, data) => {
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data])
  const head = Buffer.alloc(4); head.writeUInt32BE(data.length)
  const tail = Buffer.alloc(4); tail.writeUInt32BE(crc32(body))
  return Buffer.concat([head, body, tail])
}
const pngOf = (width, height) => {
  const header = Buffer.alloc(13)
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4)
  header[8] = 8; header[9] = 2
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header), chunk('IDAT', deflateSync(Buffer.alloc(height * (1 + 3 * width)))),
    chunk('IEND', Buffer.alloc(0))]).toString('base64')
}
const png = pngOf(40, 60)
const bytes = Buffer.from('%PDF-1.7\nform author source\n')
const sha = createHash('sha256').update(bytes).digest('hex')
const staged = Buffer.from('%PDF-1.7\nverified fillable copy\n')
const stagedSha = createHash('sha256').update(staged).digest('hex')
const PREVIEW_ID = 'a'.repeat(64)
const info = { source_sha256: sha, page_count: 3, page_index: 0, label: 'Workpaper',
  media_box: [0, 0, 420, 640], crop_box: [10, 20, 410, 620], display_size: [400, 600], rotation: 0,
  before_png: png, privatePath: '/secret/source.pdf' }
const fields = [
  { kind: 'text', name: 'taxpayer_name', page_number: 1, rect: [0.1, 0.1, 0.5, 0.05] },
  { kind: 'checkbox', name: 'agree', page_number: 2, rect: [0.1, 0.3, 0.04, 0.03] }]
const plan = { source_sha256: sha, fields, preview_page_number: 1 }
const withFields = list => ({ ...plan, fields: list })

// ---- engine and Electron doubles ------------------------------------------------------
let handlers = new Map()
let calls = []
const state = { mode: '', patch: {}, gates: {}, activeWorkingCopy: '', failRemove: false,
  dialogs: { open: 0, save: 0 }, openResult: { canceled: true, filePaths: [] }, saveResult: { canceled: true, filePath: '' } }
const gate = () => {
  const g = {}
  g.startedPromise = new Promise(resolve => { g.started = resolve })
  g.releasedPromise = new Promise(resolve => { g.release = resolve })
  return g
}
const patched = (cmd, base) => ({ ...base, ...(state.patch[cmd] ?? {}) })
async function runEngine(command) {
  calls.push(structuredClone(command))
  if (state.mode === 'raw_error' && command.cmd !== 'extract_info')
    throw Error('EACCES /private/client/source.pdf')
  const pause = state.gates[command.cmd]
  switch (command.cmd) {
    case 'extract_info':
      if (state.mode === 'unsupported') return { ok: false, error: 'EXTRACT_UNSUPPORTED_PDF /private/client/source.pdf' }
      return { ok: true, result: { source_sha256: sha, page_count: 3, labels: ['Workpaper', 'Schedule', 'Notes'] } }
    case 'crop_page_info':
      return { ok: true, result: patched('crop_page_info', { ...info, page_index: command.page_index }) }
    case 'form_author_preview':
      if (pause) { pause.started(); await pause.releasedPromise }
      return { ok: true, result: patched('form_author_preview', { preview_id: PREVIEW_ID, page_count: 3,
        source_sha256: sha, preview_page_number: command.preview_page_number, fields: command.fields,
        page_png: png, privatePath: '/secret/source.pdf' }) }
    case 'form_author_apply':
      await writeFile(command.output_path, staged)
      if (pause) { pause.started(); await pause.releasedPromise }
      let reported = command.output_path
      if (state.mode === 'alias_output') { // same file by another name; native realpath must equate them
        reported = `${command.output_path}.alias.pdf`
        await symlink(command.output_path, reported)
      }
      return { ok: true, result: patched('form_author_apply', { preview_id: command.preview_id, page_count: 3,
        source_sha256: sha, preview_page_number: command.preview_page_number, fields: command.fields, output_path: reported,
        output_sha256: state.mode === 'bad_digest' ? 'b'.repeat(64) : stagedSha }) }
    default: throw Error(`unexpected ${command.cmd}`)
  }
}

const senderA = new EventEmitter()
const senderB = new EventEmitter()
const stranger = new EventEmitter()
const trusted = new Set([senderA, senderB])
const eventA = { sender: senderA }
const assertTrusted = event => { if (!trusted.has(event.sender)) throw Error('refused IPC from an untrusted renderer') }

const note = name => console.log(`ok  ${name}`)
const rejects = (promise, pattern, label) => assert.rejects(promise, error => {
  assert.match(error.message, pattern, label)
  assert(!/\/private\/client|\/secret|EACCES/.test(error.message), `${label}: native detail leaked`)
  return true
}, label)

try {
  // ---- shared contract ---------------------------------------------------------------
  const sharedBundle = path.join(root, 'shared.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/shared/form-author.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: sharedBundle, logLevel: 'silent' })
  const shared = require(sharedBundle)
  const field = fields[0]
  assert(shared.formAuthorPlanSchema.safeParse(plan).success)
  for (const [label, bad] of [
    ['injected path', { ...plan, path: '/etc/passwd' }],
    ['injected output', { ...plan, output: '/tmp/x.pdf' }],
    ['injected field key', withFields([{ ...field, path: '/x' }])],
    ['no fields', withFields([])],
    ['101 fields', withFields(Array.from({ length: 101 }, (_, i) => ({ ...field, name: `f${i}` })))],
    ['duplicate name', withFields([field, { ...field }])],
    ['dotted name', withFields([{ ...field, name: 'a.b' }])],
    ['empty name', withFields([{ ...field, name: '' }])],
    ['121-character name', withFields([{ ...field, name: 'a'.repeat(121) }])],
    ['leading space', withFields([{ ...field, name: ' a' }])],
    ['trailing space', withFields([{ ...field, name: 'a ' }])],
    ['non-ASCII name', withFields([{ ...field, name: 'café' }])],
    ['control character name', withFields([{ ...field, name: 'a\tb' }])],
    ['radio kind', withFields([{ ...field, kind: 'radio' }])],
    ['page zero', withFields([{ ...field, page_number: 0 }])],
    ['zero-based fraction page', withFields([{ ...field, page_number: 1.5 }])],
    ['rect off page', withFields([{ ...field, rect: [0.8, 0.1, 0.5, 0.05] }])],
    ['rect negative', withFields([{ ...field, rect: [-0.1, 0.1, 0.5, 0.05] }])],
    ['rect empty', withFields([{ ...field, rect: [0.1, 0.1, 0, 0.05] }])],
    ['rect length', withFields([{ ...field, rect: [0.1, 0.1, 0.5] }])],
    ['bad sha', { ...plan, source_sha256: 'A'.repeat(64) }]
  ]) assert(!shared.formAuthorPlanSchema.safeParse(bad).success, `${label} passed the plan contract`)
  // Engine-accepted names: digits first, spaces inside, 120 characters, and case-sensitive uniqueness.
  for (const name of ['1a', 'Client name', '#1 (A/B)', 'a'.repeat(120)])
    assert(shared.formAuthorPlanSchema.safeParse(withFields([{ ...field, name }])).success, `name ${name} refused`)
  assert(shared.formAuthorPlanSchema.safeParse(withFields([field, { ...fields[1], name: 'TAXPAYER_NAME' }])).success,
    'names that differ only by case must be distinct')
  const nativeApply = { preview_id: PREVIEW_ID, page_count: 3, source_sha256: sha, preview_page_number: 1,
    fields, output_path: '/x/y.pdf', output_sha256: stagedSha }
  assert(shared.formAuthorNativeApplySchema.safeParse(nativeApply).success)
  for (const key of ['preview_id', 'page_count', 'source_sha256', 'preview_page_number', 'output_path', 'output_sha256'])
    assert(!shared.formAuthorNativeApplySchema.safeParse({ ...nativeApply, [key]: undefined }).success, `apply without ${key}`)
  assert(!shared.formAuthorNativeApplySchema.safeParse({ ...nativeApply, output_path: undefined, output: '/x/y.pdf' }).success,
    'apply accepted the non-engine output key')
  // Preview PNG is capped at the engine's 1,500,000 decoded bytes; inspection keeps its larger ceiling.
  const nativePreview = { preview_id: PREVIEW_ID, page_count: 3, source_sha256: sha, preview_page_number: 1, fields, page_png: png }
  const padded = bytesLength => 'iVBORw0KGgo' + 'A'.repeat(Math.ceil(bytesLength / 3) * 4 - 11)
  assert(shared.formAuthorNativePreviewSchema.safeParse({ ...nativePreview, page_png: padded(1_500_000) }).success,
    'preview at the engine cap refused')
  assert(!shared.formAuthorNativePreviewSchema.safeParse({ ...nativePreview, page_png: padded(1_500_003) }).success,
    'preview above the engine cap passed')
  for (const key of ['preview_id', 'source_sha256', 'preview_page_number', 'page_png'])
    assert(!shared.formAuthorNativePreviewSchema.safeParse({ ...nativePreview, [key]: undefined }).success, `preview without ${key}`)
  assert(shared.pngPixelSize(png) !== null)
  assert.deepEqual(shared.pngPixelSize(png), [40, 60])
  assert.equal(shared.pngPixelSize('iVBORw0KGgo'), null)
  assert.equal(shared.rasterMatchesDisplay(pngOf(4097, 6), [4097, 6]), null, 'oversize raster passed')
  assert.equal(shared.rasterMatchesDisplay(pngOf(40, 40), [400, 600]), null, 'wrong proportions passed')
  assert.deepEqual(shared.rasterMatchesDisplay(png, [400, 600]), [40, 60])
  note('shared contract')

  // ---- main bundle with a mocked Electron --------------------------------------------
  const mainBundle = path.join(root, 'main.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/form-author.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mainBundle, external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
      BrowserWindow: { fromWebContents: () => null } }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerFormAuthorIpc } = require(mainBundle)
  Module._load = originalLoad
  const register = hiddenDevTest => {
    handlers = new Map()
    registerFormAuthorIpc({ assertTrusted, runEngine, hiddenDevTest,
      isActiveWorkingCopy: canonical => canonical === state.activeWorkingCopy,
      removeStage: directory => {
        if (state.failRemove) throw Error('simulated cleanup failure')
        rmSync(directory, { recursive: true, force: true })
      },
      dialog: {
        showOpenDialog: async () => { state.dialogs.open++; return state.openResult },
        showSaveDialog: async (...args) => { state.dialogs.save++; state.lastSaveOptions = args.at(-1); return state.saveResult } } })
  }
  // ipcMain.handle turns a synchronous throw into a rejected invoke; do the same here.
  const callAs = async (event, name, ...args) => handlers.get(name)(event, ...args)
  const call = (name, ...args) => callAs(eventA, name, ...args)

  const source = path.join(root, 'source.pdf')
  const sourceReal = path.join(realpathSync.native(root), 'source.pdf')
  const out = name => path.join(root, name)
  const stageNames = async () => (await readdir(root)).filter(name => name.startsWith('.ledgerpdf-edit-copy-'))
  const engineCalls = cmd => calls.filter(command => command.cmd === cmd)
  const reset = () => {
    state.mode = ''; state.patch = {}; state.gates = {}; state.failRemove = false
    state.activeWorkingCopy = ''
    state.openResult = { canceled: true, filePaths: [] }; state.saveResult = { canceled: true, filePath: '' }
    calls = []
  }
  const fresh = async ({ inspect = true, preview = false } = {}) => {
    reset()
    process.env.WPT_DEV_FORM_AUTHOR_SOURCE = source
    process.env.WPT_DEV_FORM_AUTHOR_SAVE = out('authored.pdf')
    await writeFile(source, bytes)
    const selection = await call('formAuthor:choose')
    if (inspect) await call('formAuthor:inspect', selection.sourceId, 1)
    const previewed = preview ? await call('formAuthor:preview', selection.sourceId, plan) : undefined
    calls = []
    return { id: selection.sourceId, preview: previewed }
  }
  const applied = id => call('formAuthor:apply', id, plan, PREVIEW_ID)

  await writeFile(source, bytes)

  // ---- hidden-dev seams are gated ----------------------------------------------------
  register(false)
  reset()
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = source
  process.env.WPT_DEV_FORM_AUTHOR_SAVE = out('seam.pdf')
  assert.equal(await call('formAuthor:choose'), null, 'dev source seam leaked into a normal run')
  assert.equal(state.dialogs.open, 1)
  assert.deepEqual(calls, [])
  state.openResult = { canceled: false, filePaths: [source] }
  const gatedSelection = await call('formAuthor:choose')
  await call('formAuthor:inspect', gatedSelection.sourceId, 1)
  await call('formAuthor:preview', gatedSelection.sourceId, plan)
  assert.equal(await call('formAuthor:apply', gatedSelection.sourceId, plan, PREVIEW_ID), null)
  assert.equal(state.dialogs.save, 1, 'dev save seam skipped the dialog in a normal run')
  assert(state.lastSaveOptions.defaultPath.endsWith(' - fillable.pdf'))
  assert.equal(existsSync(out('seam.pdf')), false)
  // A real dialog choice completes the same trusted path.
  state.saveResult = { canceled: false, filePath: out('dialog.pdf') }
  const dialogSaved = await call('formAuthor:apply', gatedSelection.sourceId, plan, PREVIEW_ID)
  assert.equal(dialogSaved.outputName, 'dialog.pdf')
  await rm(out('dialog.pdf'))
  note('dev seams gated; dialog flow')

  register(true)

  // ---- trust and ownership -----------------------------------------------------------
  await fresh()
  const untrusted = { sender: stranger }
  for (const [name, args] of [['formAuthor:choose', []], ['formAuthor:inspect', ['x', 1]],
    ['formAuthor:preview', ['x', plan]], ['formAuthor:apply', ['x', plan, PREVIEW_ID]], ['formAuthor:close', ['x']]])
    await assert.rejects(callAs(untrusted, name, ...args), /untrusted renderer/, name)
  assert.deepEqual(calls, [], 'untrusted caller reached the engine')
  const owned = await fresh()
  const otherWindow = { sender: senderB }
  await rejects(callAs(otherWindow, 'formAuthor:inspect', owned.id, 1), /Choose the saved PDF again/, 'other window inspect')
  await rejects(callAs(otherWindow, 'formAuthor:preview', owned.id, plan), /Choose the saved PDF again/, 'other window preview')
  await rejects(callAs(otherWindow, 'formAuthor:apply', owned.id, plan, PREVIEW_ID), /Choose the saved PDF again/, 'other window apply')
  await callAs(otherWindow, 'formAuthor:close', owned.id)
  await call('formAuthor:inspect', owned.id, 1) // another window's close did not revoke this grant
  await rejects(call('formAuthor:inspect', 'not-the-handle', 1), /Choose the saved PDF again/, 'forged handle')
  assert.equal(engineCalls('form_author_preview').length, 0)
  note('trusted sender and per-window ownership')

  // ---- choose ------------------------------------------------------------------------
  reset()
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = source
  const selection = await call('formAuthor:choose')
  assert.deepEqual(Object.keys(selection).sort(), ['name', 'page_count', 'sourceId', 'source_sha256'])
  assert.equal(selection.name, 'source.pdf')
  assert.equal(selection.page_count, 3)
  assert.equal(selection.source_sha256, sha)
  assert(!JSON.stringify(selection).includes(root), 'chosen path escaped to renderer')
  assert.equal(engineCalls('extract_info')[0].path, sourceReal, 'engine did not receive the native realpath')

  const alias = out('alias.pdf')
  let symlinks = true
  try { await symlink(source, alias) } catch { symlinks = false }
  if (symlinks) {
    reset()
    process.env.WPT_DEV_FORM_AUTHOR_SOURCE = alias
    await call('formAuthor:choose')
    assert.equal(engineCalls('extract_info')[0].path, sourceReal, 'a symlink alias reached the engine')
    await rm(alias)
  }

  reset()
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = source
  await writeFile(path.join(root, '.binder.wpt-working.pdf'), bytes)
  state.activeWorkingCopy = realpathSync.native(path.join(root, '.binder.wpt-working.pdf'))
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = path.join(root, '.binder.wpt-working.pdf')
  await rejects(call('formAuthor:choose'), /binder working copy/, 'working copy')
  state.activeWorkingCopy = ''
  const privateStage = path.join(root, '.ledgerpdf-edit-copy-test')
  await mkdir(privateStage)
  await writeFile(path.join(privateStage, 'draft.pdf'), bytes)
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = path.join(privateStage, 'draft.pdf')
  await rejects(call('formAuthor:choose'), /temporary draft/, 'private draft')
  await rm(privateStage, { recursive: true })
  await writeFile(out('notes.txt'), bytes)
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = out('notes.txt')
  await rejects(call('formAuthor:choose'), /saved PDF up to 128 MiB/, 'non-pdf')
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = out('missing.pdf')
  await rejects(call('formAuthor:choose'), /available saved PDF/, 'missing')
  assert.deepEqual(calls, [], 'refused choice reached the engine')
  process.env.WPT_DEV_FORM_AUTHOR_SOURCE = source
  state.mode = 'unsupported'
  await rejects(call('formAuthor:choose'), /static PDF/, 'unsupported pdf')
  state.mode = ''
  delete process.env.WPT_DEV_FORM_AUTHOR_SOURCE
  assert.equal(await call('formAuthor:choose'), null, 'cancelled picker')
  const idBeforeNewChoice = (await fresh()).id
  const idAfterNewChoice = (await fresh()).id
  await rejects(call('formAuthor:inspect', idBeforeNewChoice, 1), /Choose the saved PDF again/, 'replaced grant')
  await call('formAuthor:inspect', idAfterNewChoice, 1)
  note('choose')

  // ---- inspect -----------------------------------------------------------------------
  let { id } = await fresh({ inspect: false })
  for (const bad of [0, 4, 1.5, '1', null, -1, Number.NaN])
    await rejects(call('formAuthor:inspect', id, bad), /physical page/, `inspect ${String(bad)}`)
  assert.deepEqual(calls, [])
  const inspected = await call('formAuthor:inspect', id, 2)
  assert.deepEqual(Object.keys(inspected).sort(),
    ['display_size', 'label', 'page_count', 'page_number', 'raster', 'rotation', 'source_sha256'])
  assert.equal(inspected.page_number, 2)
  assert.deepEqual(inspected.display_size, [400, 600])
  assert.deepEqual(inspected.raster, { png, width: 40, height: 60 })
  assert(!JSON.stringify(inspected).includes('secret'), 'native path escaped to renderer')
  const infoCall = engineCalls('crop_page_info')[0]
  assert.deepEqual(Object.keys(infoCall).sort(), ['cmd', 'include_images', 'page_index', 'path', 'source_sha256'])
  assert.equal(infoCall.page_index, 1)
  assert.equal(infoCall.source_sha256, sha)
  assert.equal(infoCall.path, sourceReal)
  for (const [label, patch] of [
    ['wrong digest', { source_sha256: 'c'.repeat(64) }], ['wrong page', { page_index: 2 }],
    ['wrong count', { page_count: 4 }], ['no raster', { before_png: undefined }],
    ['not a png', { before_png: 'AAAA'.repeat(20) }],
    ['oversize raster', { before_png: pngOf(4097, 6), media_box: [0, 0, 4097, 6], crop_box: [0, 0, 4097, 6], display_size: [4097, 6] }],
    ['wrong proportions', { before_png: pngOf(40, 40) }]]) {
    state.patch = { crop_page_info: patch }
    await rejects(call('formAuthor:inspect', id, 1), /could not be verified/, `inspect ${label}`)
  }
  state.patch = {}
  state.mode = 'raw_error'
  await rejects(call('formAuthor:inspect', id, 1), /could not be prepared safely/, 'inspect raw error')
  state.mode = ''
  note('inspect')

  // ---- preview -----------------------------------------------------------------------
  ;({ id } = await fresh())
  const asked = () => engineCalls('form_author_preview').length
  await rejects(call('formAuthor:preview', id, { ...plan, preview_page_number: 2 }), /Inspect this page/, 'page not inspected')
  await rejects(call('formAuthor:preview', id, { ...plan, path: '/etc/passwd' }), /Review 1/, 'injected path')
  await rejects(call('formAuthor:preview', id, { ...plan, output: out('x.pdf') }), /Review 1/, 'injected output')
  await rejects(call('formAuthor:preview', id, { ...plan, source_sha256: 'd'.repeat(64) }), /Review 1/, 'stale digest')
  await rejects(call('formAuthor:preview', id, withFields([{ ...field, page_number: 4 }])), /Review 1/, 'page beyond count')
  await rejects(call('formAuthor:preview', id, withFields([field, { ...field }])), /Review 1/, 'duplicate names')
  await rejects(call('formAuthor:preview', id, withFields([{ ...field, rect: [0.9, 0.9, 0.5, 0.5] }])), /Review 1/, 'rect off page')
  await rejects(call('formAuthor:preview', id, { ...plan, preview_page_number: 4 }), /Review 1/, 'preview page beyond count')
  assert.equal(asked(), 0, 'a refused plan reached the engine')
  const previewed = await call('formAuthor:preview', id, plan)
  assert.deepEqual(Object.keys(previewed).sort(),
    ['fields', 'page_count', 'preview_id', 'preview_page_number', 'raster', 'source_sha256'])
  assert.equal(previewed.preview_id, PREVIEW_ID)
  assert.deepEqual(previewed.fields, fields)
  assert.deepEqual(previewed.raster, { png, width: 40, height: 60 })
  assert(!JSON.stringify(previewed).includes('secret'), 'native path escaped to renderer')
  const previewCall = engineCalls('form_author_preview')[0]
  assert.deepEqual(Object.keys(previewCall).sort(), ['cmd', 'expected_sha256', 'fields', 'path', 'preview_page_number'])
  assert.equal(previewCall.path, sourceReal)
  assert.equal(previewCall.expected_sha256, sha)
  assert.deepEqual(previewCall.fields, fields, 'engine fields are not the ordered plan')
  assert.equal(previewCall.preview_page_number, 1)
  const reordered = [fields[1], fields[0]]
  for (const [label, patch] of [
    ['reordered fields', { fields: reordered }],
    ['moved rect', { fields: [{ ...field, rect: [0.1, 0.1, 0.5, 0.06] }, fields[1]] }],
    ['renamed field', { fields: [{ ...field, name: 'other' }, fields[1]] }],
    ['changed kind', { fields: [{ ...field, kind: 'checkbox' }, fields[1]] }],
    ['dropped field', { fields: [field] }],
    ['page count', { page_count: 4 }], ['wrong digest echo', { source_sha256: 'c'.repeat(64) }],
    ['wrong page echo', { preview_page_number: 2 }], ['no page echo', { preview_page_number: undefined }],
    ['no digest echo', { source_sha256: undefined }], ['no raster', { page_png: undefined }],
    ['raster above engine cap', { page_png: 'iVBORw0KGgo' + 'A'.repeat(2_000_004 - 11) }],
    ['oversize raster', { page_png: pngOf(4097, 6) }], ['wrong proportions', { page_png: pngOf(40, 40) }],
    ['no preview id', { preview_id: '' }]]) {
    state.patch = { form_author_preview: patch }
    await rejects(call('formAuthor:preview', id, plan), /does not match/, `preview ${label}`)
    await rejects(call('formAuthor:apply', id, plan, PREVIEW_ID), /Preview this exact/, `apply after bad preview ${label}`)
  }
  state.patch = {}
  state.mode = 'raw_error'
  await rejects(call('formAuthor:preview', id, plan), /could not be prepared safely/, 'preview raw error')
  state.mode = ''
  note('preview')

  // ---- apply refusals: no preview, wrong preview, changed plan, stale revisions -------
  ;({ id } = await fresh())
  const applies = () => engineCalls('form_author_apply').length
  await rejects(applied(id), /Preview this exact/, 'save without preview')
  ;({ id } = await fresh({ preview: true }))
  await rejects(call('formAuthor:apply', id, plan, 'f'.repeat(64)), /Preview this exact/, 'wrong preview id')
  await rejects(call('formAuthor:apply', id, plan, undefined), /Preview this exact/, 'missing preview id')
  await rejects(call('formAuthor:apply', id, { ...plan, fields: [field, { ...fields[1], rect: [0.1, 0.3, 0.05, 0.03] }] }, PREVIEW_ID),
    /Preview this exact/, 'plan changed while saving')
  await rejects(call('formAuthor:apply', id, { ...plan, fields: [fields[1], field] }, PREVIEW_ID), /Preview this exact/, 'reordered plan')
  await rejects(call('formAuthor:apply', id, { ...plan, fields: [field] }, PREVIEW_ID), /Preview this exact/, 'dropped field plan')
  await rejects(call('formAuthor:apply', id, { ...plan, output: out('hijack.pdf') }, PREVIEW_ID), /Review 1/, 'renderer output injected')
  await rejects(call('formAuthor:apply', id, { ...plan, path: source }, PREVIEW_ID), /Review 1/, 'renderer path injected')
  await call('formAuthor:inspect', id, 2) // a new inspection invalidates the earlier preview
  await rejects(applied(id), /Preview this exact/, 'stale preview after re-inspect')
  assert.equal(applies(), 0, 'a refused save reached native apply')
  assert.deepEqual(await stageNames(), [])
  assert(!existsSync(out('authored.pdf')) && !existsSync(out('hijack.pdf')))

  ;({ id } = await fresh({ preview: true }))
  await call('formAuthor:preview', id, { ...plan, fields: [field] }) // a second plan supersedes the first
  await rejects(applied(id), /Preview this exact/, 'stale preview after plan revision')
  ;({ id } = await fresh({ preview: true }))
  const oldId = id
  ;({ id } = await fresh())
  await rejects(call('formAuthor:apply', oldId, plan, PREVIEW_ID), /Choose the saved PDF again/, 'preview from previous source')
  await rejects(applied(id), /Preview this exact/, 'new grant inherited a preview')
  assert.equal(applies(), 0)

  ;({ id } = await fresh({ preview: true }))
  await writeFile(source, Buffer.from('%PDF-1.7\nrevised after preview\n'))
  await rejects(applied(id), /Choose the saved PDF again|PDF changed/, 'source revised after preview')
  await writeFile(source, bytes)
  await rejects(applied(id), /Choose the saved PDF again|Preview this exact/, 'preview survived a source revision')
  assert.equal(applies(), 0)
  note('apply refusals')

  // ---- cancel preserves the preview; destination collisions --------------------------
  ;({ id } = await fresh({ preview: true }))
  delete process.env.WPT_DEV_FORM_AUTHOR_SAVE
  const dialogsBefore = state.dialogs.save
  assert.equal(await applied(id), null, 'cancelled save did not resolve null')
  assert.equal(state.dialogs.save, dialogsBefore + 1)
  assert.equal(applies(), 0)
  const refusedDestinations = []
  const refuseAt = async (label, destination, pattern) => {
    process.env.WPT_DEV_FORM_AUTHOR_SAVE = destination
    await rejects(applied(id), pattern, label)
    refusedDestinations.push(label)
  }
  const sameAsSource = /cannot replace the source/
  await refuseAt('same path as source', source, sameAsSource)
  await refuseAt('not a pdf', out('copy.txt'), /new PDF filename/)
  await refuseAt('missing folder', path.join(root, 'nowhere', 'copy.pdf'), /folder that exists/)
  await writeFile(out('taken.pdf'), 'already here')
  await refuseAt('existing file', out('taken.pdf'), /already exists/)
  await mkdir(out('.ledgerpdf-edit-copy-x'))
  await refuseAt('private stage folder', path.join(root, '.ledgerpdf-edit-copy-x', 'copy.pdf'), /outside the private/)
  await rm(out('.ledgerpdf-edit-copy-x'), { recursive: true })
  let hardLinks = true
  try { await link(source, out('hard.pdf')) } catch { hardLinks = false }
  if (hardLinks) await refuseAt('hard link to source', out('hard.pdf'), sameAsSource)
  if (symlinks) {
    await symlink(source, out('soft.pdf'))
    await refuseAt('symlink to source', out('soft.pdf'), sameAsSource)
    await symlink(out('nowhere.pdf'), out('dangling.pdf'))
    await refuseAt('dangling symlink', out('dangling.pdf'), /already exists/)
    const folderAlias = out('folder-alias')
    await symlink(root, folderAlias, process.platform === 'win32' ? 'junction' : 'dir')
    await refuseAt('folder alias of the source folder', path.join(folderAlias, 'source.pdf'), sameAsSource)
  }
  await writeFile(out('CaseProbe.tmp'), 'x')
  if (existsSync(out('caseprobe.tmp'))) await refuseAt('case variant of source', out('SOURCE.PDF'), sameAsSource)
  assert.equal(applies(), 0, 'a refused destination reached native apply')
  assert.deepEqual(await stageNames(), [], 'refused destination left a private stage')
  assert.deepEqual(await readFile(source), bytes, 'source changed')
  // Every refusal and the cancel preserved the exact preview: a fresh name now saves it.
  process.env.WPT_DEV_FORM_AUTHOR_SAVE = out('authored.pdf')
  const savedAfterRefusals = await applied(id)
  assert.equal(savedAfterRefusals.outputName, 'authored.pdf')
  await rm(out('authored.pdf'))
  note(`cancel preserves preview; ${refusedDestinations.length} destination refusals`)

  // ---- success -----------------------------------------------------------------------
  ;({ id } = await fresh({ preview: true }))
  const saved = await applied(id)
  assert.deepEqual(saved, { outputName: 'authored.pdf', outputSha256: stagedSha, field_count: 2 })
  assert(!JSON.stringify(saved).includes(root), 'output path escaped to renderer')
  assert.deepEqual(await readFile(out('authored.pdf')), staged)
  assert.deepEqual(await readFile(source), bytes, 'source was modified')
  assert.deepEqual(await stageNames(), [], 'success left a private stage')
  const applyCall = engineCalls('form_author_apply')[0]
  assert.deepEqual(Object.keys(applyCall).sort(),
    ['cmd', 'expected_sha256', 'fields', 'output_path', 'path', 'preview_id', 'preview_page_number'])
  assert.equal(applyCall.path, sourceReal)
  assert.equal(applyCall.expected_sha256, sha)
  assert.equal(applyCall.preview_id, PREVIEW_ID)
  assert.deepEqual(applyCall.fields, fields)
  assert.notEqual(path.resolve(applyCall.output_path), out('authored.pdf'), 'engine wrote the final name directly')
  assert(path.basename(path.dirname(applyCall.output_path)).startsWith('.ledgerpdf-edit-copy-'))
  await rejects(applied(id), /Preview this exact/, 'preview reused after a save')
  assert.equal(applies(), 1)
  await rm(out('authored.pdf'))
  note('success')

  // ---- engine results that must not become a save ------------------------------------
  const failures = [
    ['bad digest', () => { state.mode = 'bad_digest' }, /prepared PDF changed/],
    ['wrong preview id', () => { state.patch = { form_author_apply: { preview_id: 'e'.repeat(64) } } }, /could not be verified/],
    ['changed fields', () => { state.patch = { form_author_apply: { fields: [fields[1], field] } } }, /could not be verified/],
    ['other output path', () => { state.patch = { form_author_apply: { output_path: out('elsewhere.pdf') } } }, /could not be verified/],
    ['non-engine output key', () => { state.patch = { form_author_apply: { output_path: undefined, output: out('elsewhere.pdf') } } }, /could not be verified/],
    ['other page count', () => { state.patch = { form_author_apply: { page_count: 9 } } }, /could not be verified/],
    ['other digest echo', () => { state.patch = { form_author_apply: { source_sha256: 'c'.repeat(64) } } }, /could not be verified/],
    ['no digest echo', () => { state.patch = { form_author_apply: { source_sha256: undefined } } }, /could not be verified/],
    ['other preview page', () => { state.patch = { form_author_apply: { preview_page_number: 2 } } }, /could not be verified/],
    ['no preview page', () => { state.patch = { form_author_apply: { preview_page_number: undefined } } }, /could not be verified/],
    ['no digest', () => { state.patch = { form_author_apply: { output_sha256: undefined } } }, /could not be verified/],
    ['raw engine error', () => { state.mode = 'raw_error' }, /could not be prepared safely/]]
  for (const [label, arm, pattern] of failures) {
    ;({ id } = await fresh({ preview: true }))
    arm()
    await rejects(applied(id), pattern, label)
    assert.deepEqual(await stageNames(), [], `${label} left a private stage`)
    assert(!existsSync(out('authored.pdf')) && !existsSync(out('elsewhere.pdf')), `${label} published a file`)
    state.mode = ''; state.patch = {}
    if (label !== 'raw engine error') // the pin survives a failed engine result so the person can retry
      assert.equal((await applied(id)).outputName, 'authored.pdf', `${label}: retry`)
    await rm(out('authored.pdf'), { force: true })
  }
  if (symlinks) { // the engine may report the staged file under another name for the same real file
    ;({ id } = await fresh({ preview: true }))
    state.mode = 'alias_output'
    assert.equal((await applied(id)).outputName, 'authored.pdf', 'aliased staged path was refused')
    assert.deepEqual(await readFile(out('authored.pdf')), staged)
    await rm(out('authored.pdf'))
    state.mode = ''
  }
  ;({ id } = await fresh({ preview: true }))
  state.failRemove = true
  const untidy = await applied(id)
  assert.equal(untidy.cleanupIncomplete, true, 'failed cleanup was not reported')
  state.failRemove = false
  for (const name of await stageNames()) await rm(out(name), { recursive: true, force: true })
  await rm(out('authored.pdf'))
  note('engine results')

  // ---- concurrency, late stale saves, close and teardown -----------------------------
  ;({ id } = await fresh({ preview: true }))
  state.gates = { form_author_apply: gate() }
  const first = applied(id)
  await state.gates.form_author_apply.startedPromise
  await rejects(applied(id), /Finish saving/, 'concurrent save')
  await rejects(call('formAuthor:inspect', id, 1), /Finish saving/, 'inspect during save')
  await rejects(call('formAuthor:preview', id, plan), /Finish saving/, 'preview during save')
  await rejects(call('formAuthor:choose'), /Finish saving/, 'choose during save')
  assert.equal(applies(), 1, 'a second save reached native apply')
  state.gates.form_author_apply.release()
  assert.equal((await first).outputName, 'authored.pdf')
  await rm(out('authored.pdf'))

  const lateCases = [
    ['source revised during generation', () => writeFile(source, Buffer.from('%PDF-1.7\nchanged during generation\n')), /PDF changed/, false],
    ['close during generation', () => call('formAuthor:close', id), /form plan changed/, true],
    ['renderer crash during generation', () => senderA.emit('render-process-gone'), /form plan changed/, true],
    ['navigation during generation', () => senderA.emit('did-navigate'), /form plan changed/, true],
    ['window destroyed during generation', () => senderA.emit('destroyed'), /form plan changed/, true],
    ['new choice during generation refused, then close', async () => {
      await rejects(call('formAuthor:choose'), /Finish saving/, 'choose')
      await call('formAuthor:close', id)
    }, /form plan changed/, true]]
  for (const [label, disturb, pattern, revoked] of lateCases) {
    ;({ id } = await fresh({ preview: true }))
    state.gates = { form_author_apply: gate() }
    const late = applied(id)
    await state.gates.form_author_apply.startedPromise
    await disturb()
    state.gates.form_author_apply.release()
    await rejects(late, pattern, label)
    assert.deepEqual(await stageNames(), [], `${label} left a private stage`)
    assert(!existsSync(out('authored.pdf')), `${label} published a stale copy`)
    await writeFile(source, bytes)
    if (revoked) await rejects(call('formAuthor:inspect', id, 1), /Choose the saved PDF again/, `${label}: grant still usable`)
    else {
      // A restored revision is usable again, but the stale preview is gone.
      await call('formAuthor:inspect', id, 1)
      await rejects(applied(id), /Preview this exact/, `${label}: stale preview survived`)
    }
  }
  // A closed window cannot reuse any old handle, and close is idempotent.
  ;({ id } = await fresh({ preview: true }))
  await call('formAuthor:close', id)
  await call('formAuthor:close', id)
  await rejects(applied(id), /Choose the saved PDF again/, 'save after close')
  await rejects(call('formAuthor:preview', id, plan), /Choose the saved PDF again/, 'preview after close')

  // A slow preview cannot land after a newer inspection or plan.
  ;({ id } = await fresh())
  state.gates = { form_author_preview: gate() }
  const slow = call('formAuthor:preview', id, plan)
  await state.gates.form_author_preview.startedPromise
  await call('formAuthor:inspect', id, 1)
  state.gates.form_author_preview.release()
  await rejects(slow, /changed while it was being prepared/, 'late preview after inspect')
  await rejects(applied(id), /Preview this exact/, 'late preview left a pin')
  state.gates = {}
  // Source revised while a preview is being built.
  state.gates = { form_author_preview: gate() }
  const revised = call('formAuthor:preview', id, plan)
  await state.gates.form_author_preview.startedPromise
  await writeFile(source, Buffer.from('%PDF-1.7\nrevised during preview\n'))
  state.gates.form_author_preview.release()
  await rejects(revised, /Choose the saved PDF again|changed/, 'source revised during preview')
  await writeFile(source, bytes)
  assert.equal(calls.filter(command => command.cmd === 'form_author_apply').length, 0)
  note('concurrency and teardown')

  console.log('PASS form-author IPC grant/preview/stage/source/collision checks')
} finally {
  for (const name of ENV) delete process.env[name]
  await rm(root, { recursive: true, force: true })
}
