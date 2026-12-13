/**
 * Headless IPC checks for "Continue editing this copy" in Edit a copy; no Electron window.
 * The real registerEditCopyIpc handlers run against a small fake engine that really hashes,
 * reads and writes files, so every refusal below is main's own decision.
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { copyFile, mkdtemp, readFile, readdir, rename, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-edit-continue-'))
const handlers = new Map()
const sender = new EventEmitter()
const otherSender = new EventEmitter()
const event = { sender }
const source = path.join(root, 'source.pdf')
const png = path.join(root, 'replacement.png')
const sourceBytes = Buffer.from('%PDF-1.7\nedit continue source\n')
const parents = new Map()
const commands = []
let saveDialogs = 0
let lieAboutDigest = false

const sha = async file => createHash('sha256').update(await readFile(file)).digest('hex')
const exists = file => stat(file).then(() => true, () => false)
const names = async () => (await readdir(root)).sort()
const id64 = value => createHash('sha256').update(value).digest('hex')

const pauses = new Map()
function pauseNext(cmd) {
  const entered = Promise.withResolvers()
  const blocked = Promise.withResolvers()
  pauses.set(cmd, () => { entered.resolve(); return blocked.promise })
  return { entered: entered.promise, release: blocked.resolve }
}

async function fakeEngine(command) {
  const pause = pauses.get(command.cmd)
  if (pause) {
    pauses.delete(command.cmd)
    await pause()
  }
  commands.push(command)
  const fail = error => ({ ok: false, error })
  if (command.cmd === 'edit_copy_targets' || command.cmd === 'image_copy_targets') {
    const actual = await sha(command.path)
    if (command.expectedSha256 && command.expectedSha256 !== actual) return fail('The PDF changed. sha256 mismatch')
    return { ok: true, result: { sha256: actual, pageIndex: command.pageIndex, pageCount: 1, targets: [],
      targetCount: 0, capped: false, ...(parents.has(actual) ? { parentSha256: parents.get(actual) } : {}) } }
  }
  if (command.cmd === 'edit_copy_preview') {
    if (await sha(command.path) !== command.expectedSha256) return fail('The PDF changed. sha256 mismatch')
    return { ok: true, result: { sha256: command.expectedSha256, pageIndex: command.pageIndex,
      targetId: command.targetId, before: '1.00', after: command.replacement ?? '', rect: [0, 0, 1, 1],
      previewId: 'text-' + commands.length, affectedLinks: 0 } }
  }
  if (command.cmd === 'image_copy_preview') {
    if (await sha(command.path) !== command.expectedSha256) return fail('The PDF changed. sha256 mismatch')
    return { ok: true, result: { sha256: command.expectedSha256, pageIndex: command.pageIndex,
      targetId: command.targetId, rect: [0, 0, 1, 1], before: 'old image', after: 'new image',
      previewId: 'image-' + commands.length, affectedLinks: 0,
      replacementSha256: command.expectedReplacementSha256 } }
  }
  if (command.cmd === 'edit_copy_apply' || command.cmd === 'image_copy_apply') {
    const before = await sha(command.path)
    if (before !== command.expectedSha256) return fail('The PDF changed. sha256 mismatch')
    if (await exists(command.output)) return fail('That destination already exists. Choose a new filename.')
    const bytes = Buffer.concat([await readFile(command.path),
      Buffer.from(`% ${command.cmd} ${command.replacement ?? command.targetId}\n`)])
    await writeFile(command.output, bytes)
    const after = createHash('sha256').update(bytes).digest('hex')
    parents.set(after, before)
    return { ok: true, result: { output: command.output, outputSha256: lieAboutDigest ? id64('lie') : after } }
  }
  if (command.cmd === 'edit_copy_restore') {
    const current = await sha(command.path)
    const parent = parents.get(current)
    if (current !== command.expectedSha256) return fail('The PDF changed. sha256 mismatch')
    if (!parent || await sha(command.originalPath) !== parent) return fail('That is not the PDF this copy was edited from.')
    if (await exists(command.output)) return fail('That destination already exists.')
    await copyFile(command.originalPath, command.output)
    return { ok: true, result: { output: command.output, outputSha256: parent } }
  }
  throw new Error(`unexpected ${command.cmd}`)
}

let openViaDialog = false
function register(registerEditCopyIpc, hiddenDevTest) {
  registerEditCopyIpc({
    assertTrusted: ev => { if (ev.untrusted) throw new Error('untrusted sender') },
    runEngine: fakeEngine,
    dialog: { showOpenDialog: async () => {
        if (!openViaDialog) throw new Error('unexpected open dialog')
        return { canceled: false, filePaths: [source] }
      },
      showSaveDialog: async () => { saveDialogs++; return { canceled: true, filePath: '' } } },
    defaultDir: async () => root, hiddenDevTest })
}

const call = (name, ...args) => handlers.get(name)(event, ...args)
const callAs = (ev, name, ...args) => handlers.get(name)(ev, ...args)
const sequence = (...files) => { process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE = JSON.stringify(files) }
const out = name => path.join(root, name)

const open = async () => (await call('editCopy:open')).sourceId
const textEdit = (sha256, replacement) => ({ pageIndex: 0, targetId: 'run-1', expectedSha256: sha256, replacement })
async function saveText(sourceId, replacement) {
  const listed = await call('editCopy:targets', sourceId, 0)
  const edit = textEdit(listed.sha256, replacement)
  const preview = await call('editCopy:preview', sourceId, edit)
  return { listed, edit, preview, saved: await call('editCopy:save', sourceId, edit, preview.previewId) }
}
async function saveImage(sourceId) {
  const listed = await call('imageCopy:targets', sourceId, 0)
  const chosen = await call('imageCopy:choose', sourceId)
  const edit = { pageIndex: 0, targetId: 'image-1', expectedSha256: listed.sha256,
    replacementId: chosen.replacementId, expectedReplacementSha256: chosen.sha256 }
  const preview = await call('imageCopy:preview', sourceId, edit)
  return { listed, edit, preview, saved: await call('imageCopy:save', sourceId, edit, preview.previewId) }
}

try {
  await writeFile(source, sourceBytes)
  await writeFile(png, Buffer.from('not a real png, only its identity is checked here'))
  process.env.WPT_DEV_EDIT_COPY_SOURCE = source
  process.env.WPT_DEV_IMAGE_COPY_PNG = png
  const sourceSha = await sha(source)

  const mainBundle = path.join(root, 'main.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/edit-copy.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mainBundle,
    external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) } }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerEditCopyIpc } = require(mainBundle)
  Module._load = originalLoad
  register(registerEditCopyIpc, true)

  // 1. The scripted sequence is strict. Bad lists never reach the engine or write a file.
  const baseline = await names()
  let id = await open()
  const first = await call('editCopy:targets', id, 0)
  const guarded = await call('editCopy:preview', id, textEdit(first.sha256, '9.00'))
  for (const bad of ['not json', '{}', '[]', '["relative.pdf"]', JSON.stringify([out('a.pdf'), out('a.pdf')]),
    JSON.stringify(Array.from({ length: 9 }, (_, i) => out(`n${i}.pdf`))), JSON.stringify([out('a.pdf'), 7])]) {
    process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE = bad
    await assert.rejects(call('editCopy:save', id, textEdit(first.sha256, '9.00'), guarded.previewId),
      /Scripted save destinations/, `accepted bad sequence ${bad}`)
  }
  assert.deepEqual(await names(), baseline, 'a rejected sequence wrote a file')
  assert.equal(commands.some(command => command.cmd === 'edit_copy_apply'), false)

  // 2. Two text edits in one window. The first output and the original stay as written.
  const out1 = out('edit-1.pdf'), out2 = out('edit-2.pdf'), out3 = out('edit-3.pdf')
  sequence(out1, out2, out3)
  id = await open()
  const one = await saveText(id, '9.00')
  assert.equal(one.saved.output, out1)
  assert.match(one.saved.continueId, /^[0-9a-f-]{36}$/)
  assert.equal(one.saved.continueId.includes(path.sep), false, 'continue handle is not a path')
  assert.equal(one.saved.outputSha256, await sha(out1))
  assert.deepEqual(await readFile(source), sourceBytes)
  const out1Sha = await sha(out1)
  const out1Bytes = await readFile(out1)

  const before = commands.length, namesBefore = await names()
  const continued = await call('editCopy:continue', id, one.saved.continueId)
  assert.equal(commands.length, before, 'continue ran the engine')
  assert.deepEqual(await names(), namesBefore, 'continue wrote a file')
  assert.equal(continued.name, 'edit-1.pdf')
  assert.equal(continued.sha256, out1Sha)
  assert.notEqual(continued.sourceId, id)
  assert.deepEqual(Object.keys(continued).sort(), ['name', 'sha256', 'sourceId'], 'native path escaped')
  await assert.rejects(call('editCopy:targets', id, 0), /Select the saved PDF again/, 'old selection stayed usable')
  await assert.rejects(call('editCopy:continue', id, one.saved.continueId), /no longer the latest/, 'continue was repeatable')

  // Fresh targets come from the exact saved output, with the digest bound by main even if omitted.
  const fresh = await call('editCopy:targets', continued.sourceId, 0)
  assert.equal(fresh.sha256, out1Sha)
  assert.equal(commands.findLast(command => command.cmd === 'edit_copy_targets').expectedSha256, out1Sha)
  assert.equal(fresh.parentSha256, sourceSha)
  await assert.rejects(call('editCopy:targets', continued.sourceId, 0, sourceSha), /saved copy changed/)
  await assert.rejects(call('imageCopy:targets', continued.sourceId, 0, sourceSha), /saved copy changed/)
  // The earlier preview does not carry over; a fresh preview and explicit new output are required.
  await assert.rejects(call('editCopy:save', continued.sourceId, one.edit, one.preview.previewId),
    /saved copy changed|Preview the current change/)
  await assert.rejects(call('editCopy:save', continued.sourceId, textEdit(out1Sha, '7.00'), one.preview.previewId),
    /Preview the current change/)
  await assert.rejects(call('editCopy:preview', continued.sourceId, textEdit(sourceSha, '7.00')), /saved copy changed/)
  const secondPreview = await call('editCopy:preview', continued.sourceId, textEdit(out1Sha, '7.00'))
  await assert.rejects(call('editCopy:save', continued.sourceId, textEdit(sourceSha, '7.00'), secondPreview.previewId),
    /saved copy changed/)
  const secondSaved = await call('editCopy:save', continued.sourceId, textEdit(out1Sha, '7.00'), secondPreview.previewId)
  assert.equal(secondSaved.output, out2)
  assert.notEqual(secondSaved.outputSha256, out1Sha)
  const applied = commands.findLast(command => command.cmd === 'edit_copy_apply')
  assert.equal(path.basename(applied.path), 'edit-1.pdf', 'second edit did not start from the first output')
  const out2Text = (await readFile(out2)).toString()
  assert.match(out2Text, /edit_copy_apply 9\.00/, 'first edit missing from the last output')
  assert.match(out2Text, /edit_copy_apply 7\.00/, 'second edit missing from the last output')
  assert.deepEqual(await readFile(out1), out1Bytes, 'first output changed')
  assert.deepEqual(await readFile(source), sourceBytes, 'original changed')

  // Restore keeps its immediate-parent meaning and offers no continuation.
  process.env.WPT_DEV_EDIT_COPY_ORIGINAL = out1
  process.env.WPT_DEV_EDIT_COPY_RESTORE = out('restored-parent.pdf')
  const continuedAgain = await call('editCopy:continue', continued.sourceId, secondSaved.continueId)
  const restoredInfo = await call('editCopy:targets', continuedAgain.sourceId, 0)
  assert.equal(restoredInfo.parentSha256, out1Sha, 'parent is not the immediate parent')
  await assert.rejects(call('editCopy:restore', continuedAgain.sourceId, out1Sha), /saved copy changed/)
  const restored = await call('editCopy:restore', continuedAgain.sourceId, restoredInfo.sha256)
  assert.equal('continueId' in restored, false, 'restore offered a continuation')
  assert.deepEqual(await readFile(out('restored-parent.pdf')), out1Bytes, 'restore did not return the immediate parent')
  await assert.rejects(call('editCopy:continue', continuedAgain.sourceId, 'not-a-handle'), /no longer the latest/)

  // 3. Image corrections continue the same way, also from a continued selection.
  const out4 = out('image-1.pdf'), out5 = out('image-2.pdf')
  sequence(out4, out5)
  id = await open()
  const image = await saveImage(id)
  assert.equal(image.saved.output, out4)
  assert.ok(image.saved.continueId)
  const imageContinued = await call('editCopy:continue', id, image.saved.continueId)
  assert.equal(imageContinued.sha256, await sha(out4))
  assert.equal((await call('imageCopy:targets', imageContinued.sourceId, 0)).sha256, imageContinued.sha256)
  await assert.rejects(call('imageCopy:targets', imageContinued.sourceId, 0, sourceSha), /saved copy changed/)
  const imageAgain = await saveImage(imageContinued.sourceId)
  assert.equal(imageAgain.saved.output, out5)
  assert.ok(imageAgain.saved.continueId)
  assert.deepEqual(await readFile(source), sourceBytes)

  // 4. Refusals leave every file exactly as found.
  // 4a. Arbitrary values from the renderer: a path, a wrong id, another window, an untrusted sender.
  const guardOut = out('guard.pdf')
  sequence(guardOut)
  id = await open()
  const guard = await saveText(id, '5.00')
  for (const attempt of [guardOut, source, '', 7, null, undefined, guard.saved.continueId.toUpperCase()])
    await assert.rejects(call('editCopy:continue', id, attempt), /no longer the latest/)
  await assert.rejects(call('editCopy:continue', 'wrong-source', guard.saved.continueId), /no longer the latest/)
  await assert.rejects(callAs({ sender: otherSender }, 'editCopy:continue', id, guard.saved.continueId), /no longer the latest/)
  await assert.rejects(callAs({ sender, untrusted: true }, 'editCopy:continue', id, guard.saved.continueId), /untrusted/)
  assert.ok((await call('editCopy:continue', id, guard.saved.continueId)).sourceId, 'a refusal consumed the handle')

  // 4b. Changed bytes of the same size, then a refused retry.
  const changedOut = out('changed.pdf')
  sequence(changedOut)
  id = await open()
  const changed = await saveText(id, '5.10')
  const original = await readFile(changedOut)
  const tampered = Buffer.from(original)
  tampered[tampered.length - 3] ^= 1
  await writeFile(changedOut, tampered)
  let snapshot = await names()
  await assert.rejects(call('editCopy:continue', id, changed.saved.continueId), /changed after it was saved/)
  await assert.rejects(call('editCopy:continue', id, changed.saved.continueId), /changed after it was saved/)
  assert.deepEqual(await readFile(changedOut), tampered, 'a refusal rewrote the changed file')
  assert.deepEqual(await names(), snapshot)

  // 4c. Same bytes, different file (replaced in place), then restored by the user: still refused.
  const replacedOut = out('replaced.pdf')
  sequence(replacedOut)
  id = await open()
  const replaced = await saveText(id, '5.20')
  const copy = out('replacement-copy.tmp')
  await writeFile(copy, await readFile(replacedOut))
  await rename(copy, replacedOut)
  snapshot = await names()
  await assert.rejects(call('editCopy:continue', id, replaced.saved.continueId), /changed after it was saved/)
  assert.deepEqual(await names(), snapshot)

  // 4d. Missing, then the same file back in place: nothing was consumed.
  const missingOut = out('missing.pdf')
  sequence(missingOut)
  id = await open()
  const missing = await saveText(id, '5.30')
  const missingBytes = await readFile(missingOut)
  await rm(missingOut)
  await assert.rejects(call('editCopy:continue', id, missing.saved.continueId), /saved copy is missing/)
  assert.equal(await exists(missingOut), false, 'a refusal recreated the missing file')
  await writeFile(missingOut, missingBytes)

  // 4e. Superseded by a newer save from the same selection, and by choosing again.
  const nextA = out('super-a.pdf'), nextB = out('super-b.pdf')
  sequence(nextA, nextB)
  id = await open()
  const a = await saveText(id, '6.00')
  const bPreview = await call('editCopy:preview', id, textEdit(a.listed.sha256, '6.50'))
  const b = await call('editCopy:save', id, textEdit(a.listed.sha256, '6.50'), bPreview.previewId)
  assert.notEqual(a.saved.continueId, b.continueId)
  await assert.rejects(call('editCopy:continue', id, a.saved.continueId), /no longer the latest/)
  const reopened = await open()
  await assert.rejects(call('editCopy:continue', id, b.continueId), /no longer the latest/)
  await assert.rejects(call('editCopy:continue', reopened, b.continueId), /no longer the latest/)

  // 4f. A destination that already exists is refused by the engine, preserved, and offers no handle.
  const taken = out('taken.pdf')
  await writeFile(taken, 'someone else wrote this')
  sequence(taken)
  id = await open()
  const existing = await call('editCopy:targets', id, 0)
  const existingPreview = await call('editCopy:preview', id, textEdit(existing.sha256, '8.00'))
  await assert.rejects(call('editCopy:save', id, textEdit(existing.sha256, '8.00'), existingPreview.previewId),
    /destination already exists/)
  assert.equal((await readFile(taken)).toString(), 'someone else wrote this')
  await assert.rejects(call('editCopy:continue', id, existingPreview.previewId), /no longer the latest/)

  // 4g. A save whose reported digest main cannot confirm gives no continuation.
  const unverified = out('unverified.pdf')
  sequence(unverified)
  lieAboutDigest = true
  id = await open()
  const lied = await saveText(id, '8.50')
  lieAboutDigest = false
  assert.equal('continueId' in lied.saved, false)
  await assert.rejects(call('editCopy:continue', id, lied.preview.previewId), /no longer the latest/)

  // 4h. The list is used in order and then refuses; the single-path variable still works alone.
  const only = out('only.pdf')
  sequence(only)
  id = await open()
  const o = await saveText(id, '4.00')
  assert.equal(o.saved.output, only)
  const oPreview = await call('editCopy:preview', id, textEdit(o.listed.sha256, '4.50'))
  await assert.rejects(call('editCopy:save', id, textEdit(o.listed.sha256, '4.50'), oPreview.previewId), /used up/)
  delete process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE
  const single = out('single.pdf')
  process.env.WPT_DEV_EDIT_COPY_SAVE = single
  id = await open()
  const s = await saveText(id, '3.00')
  assert.equal(s.saved.output, single)
  assert.ok(s.saved.continueId)
  assert.ok((await call('editCopy:continue', id, s.saved.continueId)).sourceId)

  // Cancel a repick, then start Save while a second pick is reading targets.
  // Neither picker may consume the preview or supersede an active save.
  id = await open()
  const pendingEdit = textEdit(sourceSha, '7.00')
  const reviewed = await call('editCopy:preview', id, pendingEdit)
  process.env.WPT_DEV_EDIT_COPY_REPICK = 'cancel'
  assert.equal(await call('editCopy:open'), null)
  delete process.env.WPT_DEV_EDIT_COPY_REPICK
  const raceOutput = out('save-during-pick.pdf')
  sequence(raceOutput)
  const lookup = pauseNext('edit_copy_targets')
  const apply = pauseNext('edit_copy_apply')
  const picking = open()
  await Promise.race([lookup.entered, picking.then(() => assert.fail('repick skipped target validation'))])
  const saving = call('editCopy:save', id, pendingEdit, reviewed.previewId)
  try {
    await Promise.race([apply.entered, saving.then(() => assert.fail('save skipped apply'))])
    lookup.release()
    await assert.rejects(picking, /Finish saving/)
  } finally {
    lookup.release()
    apply.release()
  }
  const savedDuringPick = await saving
  assert.equal(savedDuringPick.output, raceOutput)
  assert.ok((await call('editCopy:continue', id, savedDuringPick.continueId)).sourceId)

  // A successful switch, even to identical bytes, revokes the old preview.
  id = await open()
  const oldText = await call('editCopy:preview', id, pendingEdit)
  const unused = out('stale-preview.pdf')
  sequence(unused)
  const switched = await open()
  assert.notEqual(switched, id)
  assert.equal(commands.at(-1).includePageImage, false)
  assert.equal(commands.at(-1).targetLimit, 1)
  await assert.rejects(call('editCopy:save', id, pendingEdit, oldText.previewId), /Select the saved PDF/)
  await assert.rejects(call('editCopy:save', switched, pendingEdit, oldText.previewId), /Preview/)
  const originalPng = await call('imageCopy:choose', switched)
  const stalePngEdit = { pageIndex: 0, targetId: 'image-1', expectedSha256: sourceSha,
    replacementId: originalPng.replacementId, expectedReplacementSha256: originalPng.sha256 }
  const oldImage = await call('imageCopy:preview', switched, stalePngEdit)
  const nextPng = await call('imageCopy:choose', switched, oldImage.previewId)
  assert.notEqual(originalPng.replacementId, nextPng.replacementId)
  await assert.rejects(call('imageCopy:save', switched, stalePngEdit, oldImage.previewId), /Preview/)
  assert.equal(await exists(unused), false)

  // 5. Outside the hidden development build the scripted variables are ignored: the real dialogs run.
  register(registerEditCopyIpc, false)
  sequence(out('ignored-a.pdf'), out('ignored-b.pdf'))
  await assert.rejects(call('editCopy:open'), /unexpected open dialog/, 'scripted source applied outside the hidden build')
  openViaDialog = true
  id = await open()
  const plain = await call('editCopy:targets', id, 0)
  const plainPreview = await call('editCopy:preview', id, textEdit(plain.sha256, '2.00'))
  assert.equal(await call('editCopy:save', id, textEdit(plain.sha256, '2.00'), plainPreview.previewId), null)
  assert.equal(saveDialogs, 1, 'the save dialog was skipped')
  assert.equal(await exists(out('ignored-a.pdf')), false)

  console.log('PASS edit-copy continue IPC identity/digest/binding/supersede/refusal checks')
} finally {
  for (const key of ['WPT_DEV_EDIT_COPY_SOURCE', 'WPT_DEV_EDIT_COPY_SAVE', 'WPT_DEV_EDIT_COPY_SAVE_SEQUENCE',
    'WPT_DEV_EDIT_COPY_ORIGINAL', 'WPT_DEV_EDIT_COPY_RESTORE', 'WPT_DEV_IMAGE_COPY_PNG']) delete process.env[key]
  await rm(root, { recursive: true, force: true })
}
