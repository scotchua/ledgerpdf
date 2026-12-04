/** Focused main IPC contract checks without opening Electron or a native dialog. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtemp, readFile, rename, rm, truncate, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-form-ipc-'))
const handlers = new Map()
const sender = new EventEmitter()
const event = { sender }
const sha = 'a'.repeat(64)
const outputSha = 'b'.repeat(64)
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9YfB5mAAAAAASUVORK5CYII='
const rect = [0.1, 0.2, 0.3, 0.04]
const field = { id: 'field-1', label: 'Invoice number', kind: 'text', value: 'DRAFT', rect }
const second = { id: 'field-2', label: 'Reference', kind: 'text', value: 'SECOND', rect: [0.1, 0.3, 0.3, 0.04] }
const fields = { source_sha256: sha, page_count: 2, page_index: 0,
  field_count: 1, fields: [field], page_png: png, privatePath: '/secret/source.pdf' }
const fieldsPage2 = { ...fields, page_index: 1, fields: [second] }
const preview = { source_sha256: sha, page_count: 2, page_index: 0,
  field_id: field.id, before: 'DRAFT', after: 'FINAL', rect,
  preview_id: 'preview-1', before_png: png, after_png: png,
  privatePath: '/secret/source.pdf' }
const source = path.join(root, 'source.pdf')
const output = path.join(root, 'filled.pdf')
let mode = ''
let applyCalls = 0
let replyOverride = null
let cancelSave = false

try {
  const bundle = path.join(root, 'form-copy.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/form-copy.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: bundle, external: ['electron'],
    logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return {
      ipcMain: { handle: (name, fn) => handlers.set(name, fn) },
      BrowserWindow: { fromWebContents: () => null }
    }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerFormCopyIpc } = require(bundle)
  Module._load = originalLoad
  registerFormCopyIpc({ assertTrusted: () => {}, hiddenDevTest: true,
    dialog: { showOpenDialog: async () => { throw Error('unexpected dialog') },
      showSaveDialog: async () => cancelSave ? { canceled: true, filePath: '' } : (() => { throw Error('unexpected dialog') })() },
    runEngine: async command => {
      if (command.cmd === 'form_fields') return { ok: true, result: replyOverride ??
        (command.page_index === 1 ? fieldsPage2 : fields) }
      if (command.cmd === 'form_fill_preview') return { ok: true, result: replyOverride ?? preview }
      if (command.cmd === 'form_fill_apply') {
        ++applyCalls
        if (mode === 'stale') return { ok: false, error: 'FORM_SOURCE_CHANGED: source changed' }
        return { ok: true, result: replyOverride ?? { ...preview,
          output_path: command.output_path, output_sha256: outputSha,
          privatePath: '/secret/source.pdf' } }
      }
      if (command.cmd === 'form_batch_preview' || command.cmd === 'form_batch_apply') {
        if (command.cmd === 'form_batch_apply') ++applyCalls
        if (mode === 'stale') return { ok: false, error: 'FORM_SOURCE_CHANGED: source changed' }
        const rows = command.changes.map(item => {
          const original = item.field_id === field.id ? field : second
          return { page_index: item.page_index, field_id: item.field_id,
            label: original.label, kind: original.kind, rect: original.rect,
            before: original.value, after: item.value, privatePath: '/secret/source.pdf' }
        })
        const result = { source_sha256: sha, page_count: 2, preview_id: 'batch-1',
          changes: rows, preview_field_id: command.preview_field_id ?? rows[0].field_id,
          before_png: png, after_png: png, privatePath: '/secret/source.pdf' }
        if (command.cmd === 'form_batch_apply') {
          delete result.before_png; delete result.after_png
          delete result.preview_field_id
          result.output_path = command.output_path
          result.output_sha256 = outputSha
        }
        return { ok: true, result: replyOverride ?? result }
      }
      throw Error('unexpected command')
    } })
  const call = (name, ...args) => handlers.get(`formCopy:${name}`)(event, ...args)
  const choose = async () => {
    process.env.WPT_DEV_FORM_COPY_SOURCE = source
    return (await call('open')).sourceId
  }
  const change = { page_index: 0, source_sha256: sha, field_id: field.id, value: 'FINAL' }
  const ready = async () => {
    const id = await choose()
    const listed = await call('fields', id, 0)
    assert.equal('privatePath' in listed, false, 'native path leaked in fields')
    const shown = await call('preview', id, change)
    assert.equal('privatePath' in shown, false, 'native path leaked in preview')
    return id
  }

  await writeFile(source, '%PDF-1.7\n')
  process.env.WPT_DEV_FORM_COPY_SAVE = output
  let id = await ready()
  assert.deepEqual(await call('save', id, change, preview.preview_id),
    { output, outputSha256: outputSha })
  await assert.rejects(call('save', id, change, preview.preview_id), /Preview this exact/,
    'successful save retained its preview pin')
  await call('close', id)
  await assert.rejects(call('fields', id, 0), /Choose the saved PDF again/)

  id = await ready()
  sender.emit('did-navigate')
  await assert.rejects(call('save', id, change, preview.preview_id), /Choose the saved PDF again/)
  assert.equal(sender.listenerCount('did-navigate'), 1)

  id = await ready()
  await writeFile(output, 'already exists')
  await assert.rejects(call('save', id, change, preview.preview_id), /already exists/)
  assert.equal(applyCalls, 1, 'collision reached native apply')
  await rm(output)

  id = await ready()
  process.env.WPT_DEV_FORM_COPY_SAVE = source
  await assert.rejects(call('save', id, change, preview.preview_id), /new PDF filename/)
  assert.equal(applyCalls, 1, 'same-source target reached native apply')
  process.env.WPT_DEV_FORM_COPY_SAVE = path.join(root, 'wrong.txt')
  id = await ready()
  await assert.rejects(call('save', id, change, preview.preview_id), /new PDF filename/)
  process.env.WPT_DEV_FORM_COPY_SAVE = output

  id = await ready()
  mode = 'stale'
  await assert.rejects(call('save', id, change, preview.preview_id), /PDF changed/)
  mode = ''
  assert.equal((await readFile(source, 'utf8')).startsWith('%PDF-'), true)

  id = await ready()
  const replacement = path.join(root, 'replacement.pdf')
  await writeFile(replacement, '%PDF-1.7\nchanged inode\n')
  await rename(replacement, source)
  await assert.rejects(call('save', id, change, preview.preview_id), /Choose the saved PDF again/)

  replyOverride = { ...fields, page_png: 'iVBORw0KGgo' + 'A'.repeat(2_000_001) }
  id = await choose()
  await assert.rejects(call('fields', id, 0), /incomplete/,
    'oversize native image crossed the renderer boundary')
  replyOverride = { ...fields, fields: [{ ...field, rect: [-1, 0, 0.3, 0.04] }] }
  await assert.rejects(call('fields', id, 0), /incomplete/,
    'invalid native geometry crossed the renderer boundary')
  replyOverride = null

  id = await choose()
  await call('fields', id, 0)
  replyOverride = { ...preview, before: 'another field', privatePath: '/secret/source.pdf' }
  await assert.rejects(call('preview', id, change), /preview changed/,
    'mismatched native preview became a publishable pin')
  replyOverride = null
  await call('preview', id, change)
  replyOverride = { ...preview, output_path: output, output_sha256: outputSha,
    preview_id: 'a different preview' }
  await assert.rejects(call('save', id, change, preview.preview_id), /could not be verified/,
    'a mismatched native apply response was accepted')
  replyOverride = null
  await assert.rejects(call('save', id, change, preview.preview_id), /Preview this exact/,
    'failed save retained its preview pin')

  id = await choose()
  await call('fields', id, 0)
  await call('fields', id, 1)
  const packet = { source_sha256: sha, changes: [
    { page_index: 0, field_id: field.id, value: 'PACKET' },
    { page_index: 1, field_id: second.id, value: 'NEW-REF' }
  ] }
  const packetPreview = await call('batchPreview', id, { ...packet, preview_field_id: second.id })
  assert.equal(packetPreview.changes.length, 2, 'page navigation lost a queued source field')
  assert.equal(packetPreview.preview_field_id, second.id)
  assert.equal('privatePath' in packetPreview, false)
  assert.equal('privatePath' in packetPreview.changes[0], false)
  await assert.rejects(call('batchSave', id, { ...packet, changes: [...packet.changes].reverse() },
    packetPreview.preview_id), /Preview this exact field queue/,
    'reordered field plan reused a preview pin')
  delete process.env.WPT_DEV_FORM_COPY_SAVE
  cancelSave = true
  assert.equal(await call('batchSave', id, packet, packetPreview.preview_id), null)
  cancelSave = false
  process.env.WPT_DEV_FORM_COPY_SAVE = output
  assert.deepEqual(await call('batchSave', id, packet, packetPreview.preview_id),
    { output, outputSha256: outputSha }, 'cancel did not preserve the exact plan for retry')
  await assert.rejects(call('batchSave', id, packet, packetPreview.preview_id), /Preview this exact field queue/)

  id = await choose()
  await call('fields', id, 0)
  await assert.rejects(call('batchPreview', id, packet), /queue changed/,
    'unread page entered the packet plan')
  await call('fields', id, 1)
  await assert.rejects(call('batchPreview', id, { ...packet, changes: [...packet.changes, packet.changes[0]] }),
    /distinct supported form fields/)
  const bad = { ...packet, changes: [{ ...packet.changes[0], field_id: 'unknown' }] }
  await assert.rejects(call('batchPreview', id, bad), /queue changed/)
  await call('batchPreview', id, packet)
  mode = 'stale'
  await assert.rejects(call('batchSave', id, packet, 'batch-1'), /PDF changed/)
  mode = ''
  await assert.rejects(call('batchSave', id, packet, 'batch-1'), /Preview this exact field queue/)

  const huge = path.join(root, 'huge.pdf')
  await writeFile(huge, '%PDF-1.7\n')
  await truncate(huge, 128 * 1024 * 1024 + 1)
  process.env.WPT_DEV_FORM_COPY_SOURCE = huge
  await assert.rejects(call('open'), /128 MiB/)
  console.log('PASS form copy IPC: reply whitelist, batch plan, cancel/retry, size and stale guards')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  delete process.env.WPT_DEV_FORM_COPY_SAVE
  await rm(root, { recursive: true, force: true })
}
