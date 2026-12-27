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
const numericFields = [
  { ...field, label: 'Amount', value: '200.00', format: { kind: 'number', decimals: 2 } },
  { ...second, label: 'Adjustment', value: '$1.00', format: { kind: 'currency', decimals: 2 } }
]
const signedField = { ...numericFields[0], value: '0.00', display_value: '-0.00' }
const preview = { source_sha256: sha, page_count: 2, page_index: 0,
  field_id: field.id, before: 'DRAFT', after: 'FINAL', rect,
  preview_id: 'preview-1', before_png: png, after_png: png,
  privatePath: '/secret/source.pdf' }
// The exact refusal text from _refuse_overprecise_overrides in engine/workpaper_engine/form_copy.py.
const heldOverrides = "FORM_UNSUPPORTED_FIELD: Manual overrides saved with more decimal places than they show: 'tot', 'alt'. " +
  'Replace or reset each one by name, then preview again. No copy was written.'
const source = path.join(root, 'source.pdf')
const output = path.join(root, 'filled.pdf')
let mode = ''
let applyCalls = 0
let replyOverride = null
let cancelSave = false
let lastCommand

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
      lastCommand = command
      if (mode === 'override' && command.cmd !== 'form_fields') return { ok: false, error: heldOverrides }
      if (command.cmd === 'form_calc_preview')
        return { ok: true, result: { source_sha256: sha, page_count: 2, order: [], recalculated: [] } }
      if (command.cmd === 'form_fields' && mode === 'signed')
        return { ok: true, result: replyOverride ?? { ...fields, fields: [signedField] } }
      if (command.cmd === 'form_fields' && mode === 'precision')
        return { ok: true, result: { ...fields, page_index: command.page_index,
          fields: [numericFields[command.page_index]] } }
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
          const original = mode === 'signed' ? signedField : mode === 'precision'
            ? numericFields[item.page_index]
            : item.field_id === field.id ? field : second
          const after = mode === 'precision' ? ['200.55', '$0.00'][item.page_index] : item.value
          return { page_index: item.page_index, field_id: item.field_id,
            label: original.label, kind: original.kind, rect: original.rect,
            before: original.value, after, format: original.format,
            ...(original.display_value !== undefined ? { display_before: original.display_value } : {}),
            privatePath: '/secret/source.pdf' }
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
        return { ok: true, result: typeof replyOverride === 'function' ? replyOverride(result) : replyOverride ?? result }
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

  mode = 'precision'
  id = await choose()
  await call('fields', id, 0)
  await call('fields', id, 1)
  const digits = { source_sha256: sha, changes: [
    { page_index: 0, field_id: field.id, value: '200.554' },
    { page_index: 1, field_id: second.id, value: '0.004' }
  ] }
  const precision = { ...digits, preserve_input_precision: true }
  const rounded = { ...digits, preserve_input_precision: false }
  for (const option of ['true', 1, null]) {
    const invalid = { ...digits, preserve_input_precision: option }
    const beforeInvalid = lastCommand
    for (const name of ['calcPreview', 'batchPreview', 'batchSave'])
      await assert.rejects(call(name, id, invalid, 'batch-1'), /distinct supported form fields/)
    assert.equal(lastCommand, beforeInvalid, 'invalid precision flag reached engine')
  }

  await call('calcPreview', id, precision)
  assert.equal(lastCommand.cmd, 'form_calc_preview')
  assert.equal(lastCommand.preserve_input_precision, true)
  assert.deepEqual(lastCommand.changes, digits.changes)

  const defaultPreview = await call('batchPreview', id, digits)
  assert.equal(lastCommand.preserve_input_precision, undefined)
  const previousApplyCalls = applyCalls
  await assert.rejects(call('batchSave', id, precision, defaultPreview.preview_id), /Preview this exact field queue/)
  assert.equal(applyCalls, previousApplyCalls, 'enabling precision reused a rounded preview')

  const exactPreview = await call('batchPreview', id, precision)
  assert.equal(lastCommand.cmd, 'form_batch_preview')
  assert.equal(lastCommand.preserve_input_precision, true)
  assert.deepEqual(lastCommand.changes, digits.changes)
  assert.deepEqual(exactPreview.changes.map(change => change.after), ['200.55', '$0.00'])
  await assert.rejects(call('batchSave', id, rounded, exactPreview.preview_id), /Preview this exact field queue/)
  await assert.rejects(call('batchSave', id, digits, exactPreview.preview_id), /Preview this exact field queue/)
  assert.equal(applyCalls, previousApplyCalls, 'disabling precision reused an exact preview')

  assert.deepEqual(await call('batchSave', id, precision, exactPreview.preview_id), { output, outputSha256: outputSha })
  assert.equal(lastCommand.cmd, 'form_batch_apply')
  assert.equal(lastCommand.preserve_input_precision, true)
  assert.deepEqual(lastCommand.changes, digits.changes)

  const roundedPreview = await call('batchPreview', id, rounded)
  assert.equal(lastCommand.preserve_input_precision, false)
  await call('batchSave', id, digits, roundedPreview.preview_id)
  assert.equal(lastCommand.preserve_input_precision, undefined, 'omitting the default flag changed the wire format')
  mode = ''

  mode = 'signed'
  id = await choose()
  replyOverride = { ...fields, fields: [{ ...signedField, display_value: '-1.00' }] }
  await assert.rejects(call('fields', id, 0), /field list was incomplete/)
  replyOverride = null
  const signedListing = await call('fields', id, 0)
  assert.equal(signedListing.fields[0].label, signedField.label)
  assert.equal(signedListing.fields[0].value, '0.00')
  assert.equal(signedListing.fields[0].display_value, '-0.00')
  const unsignedEdit = { source_sha256: sha, preserve_input_precision: true,
    changes: [{ page_index: 0, field_id: field.id, value: '0.00' }] }
  const withDisplayBefore = display_before => result => ({ ...result,
    changes: [{ ...result.changes[0], display_before }] })
  for (const altered of [undefined, '-1.00']) {
    replyOverride = withDisplayBefore(altered)
    await assert.rejects(call('batchPreview', id, unsignedEdit), /form packet preview/)
  }
  replyOverride = null
  let signedPreview = await call('batchPreview', id, unsignedEdit)
  assert.equal(signedPreview.changes[0].before, '0.00')
  assert.equal(signedPreview.changes[0].display_before, '-0.00')
  assert.equal(signedPreview.changes[0].after, '0.00')
  for (const altered of [undefined, '-1.00']) {
    replyOverride = withDisplayBefore(altered)
    await assert.rejects(call('batchSave', id, unsignedEdit, signedPreview.preview_id), /could not be verified/)
    replyOverride = null
    signedPreview = await call('batchPreview', id, unsignedEdit)
  }
  assert.deepEqual(await call('batchSave', id, unsignedEdit, signedPreview.preview_id),
    { output, outputSha256: outputSha })
  const clearSigned = { ...unsignedEdit, changes: [{ ...unsignedEdit.changes[0], value: '' }] }
  const clearPreview = await call('batchPreview', id, clearSigned)
  assert.equal(clearPreview.changes[0].display_before, '-0.00')
  assert.equal(clearPreview.changes[0].after, '')
  assert.deepEqual(await call('batchSave', id, clearSigned, clearPreview.preview_id),
    { output, outputSha256: outputSha })

  // Zero over a printed -0.00 is a real edit in the default mode too, not a stale queue.
  for (const flag of [{}, { preserve_input_precision: false }]) {
    const zeroEdit = { source_sha256: sha, changes: unsignedEdit.changes, ...flag }
    await call('calcPreview', id, zeroEdit)
    assert.equal(lastCommand.cmd, 'form_calc_preview')
    const zeroPreview = await call('batchPreview', id, zeroEdit)
    assert.equal(lastCommand.preserve_input_precision, flag.preserve_input_precision)
    assert.equal(zeroPreview.changes[0].display_before, '-0.00')
    assert.equal(zeroPreview.changes[0].after, '0.00')
    assert.deepEqual(await call('batchSave', id, zeroEdit, zeroPreview.preview_id),
      { output, outputSha256: outputSha })
  }
  // Retyping the printed text is no change, and a stale revision is still refused, in every mode.
  for (const flag of [{}, { preserve_input_precision: false }, { preserve_input_precision: true }]) {
    const beforeRefusal = lastCommand
    const printed = { ...flag, source_sha256: sha, changes: [{ ...unsignedEdit.changes[0], value: '-0.00' }] }
    const stale = { ...flag, source_sha256: 'c'.repeat(64), changes: unsignedEdit.changes }
    for (const name of ['calcPreview', 'batchPreview', 'batchSave']) {
      await assert.rejects(call(name, id, printed, 'batch-1'), /queue changed/)
      await assert.rejects(call(name, id, stale, 'batch-1'), /saved PDF changed/)
    }
    assert.equal(lastCommand, beforeRefusal, 'a refused signed zero queue reached engine')
  }
  mode = 'precision'
  id = await choose()
  await call('fields', id, 0)
  for (const preserve_input_precision of [false, true])
    await assert.rejects(call('batchPreview', id, { source_sha256: sha, preserve_input_precision,
      changes: [{ page_index: 0, field_id: field.id, value: '200.00' }] }), /queue changed/,
    'an unchanged ordinary number entered the queue')

  // An override with hidden digits names each field and the two controls that resolve it.
  mode = ''
  id = await choose()
  await call('fields', id, 0)
  await call('fields', id, 1)
  const beforeHeld = applyCalls
  const heldMessage = /: 'tot', 'alt'\. Open each one and choose Queue override or Reset to calculated/
  for (const preserve_input_precision of [false, true]) {
    const plan = { ...packet, preserve_input_precision }
    mode = ''
    const pinned = await call('batchPreview', id, plan)
    mode = 'override'
    await assert.rejects(call('batchSave', id, plan, pinned.preview_id), heldMessage)
    await assert.rejects(call('calcPreview', id, plan), heldMessage)
    await assert.rejects(call('batchPreview', id, plan), heldMessage)
  }
  await assert.rejects(call('preview', id, { ...change, page_index: 1, field_id: second.id }), heldMessage)
  assert.equal(applyCalls, beforeHeld, 'a refused override was published')
  mode = ''

  const huge = path.join(root, 'huge.pdf')
  await writeFile(huge, '%PDF-1.7\n')
  await truncate(huge, 128 * 1024 * 1024 + 1)
  process.env.WPT_DEV_FORM_COPY_SOURCE = huge
  await assert.rejects(call('open'), /128 MiB/)
  console.log('PASS form copy IPC: reply whitelist, batch plan, precision and signed display binding, override refusal, cancel/retry, size and stale guards')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  delete process.env.WPT_DEV_FORM_COPY_SAVE
  await rm(root, { recursive: true, force: true })
}
