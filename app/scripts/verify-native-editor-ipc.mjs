/**
 * Headless main-process IPC verification for the Advanced Native PDF Editor.
 * Drives the real main-process handler bundle against the real Python engine.
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { buildPython, REPO } from './lib/build-python.mjs'

const require = createRequire(import.meta.url)
const root = await realpath(await mkdtemp(path.join(tmpdir(), 'wpt-native-editor-ipc-')))

function runPythonEngine(command) {
  const proc = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: path.join(REPO, 'engine'),
    input: JSON.stringify(command),
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  return JSON.parse(proc.stdout)
}

try {
  // Generate a synthetic PDF via Python pikepdf
  const srcPdf = path.join(root, 'source.pdf')
  const outPdf1 = path.join(root, 'edited_1.pdf')
  const outPdf2 = path.join(root, 'edited_2.pdf')
  const linkedPdf = path.join(root, 'linked.pdf')
  const genRes = spawnSync(
    buildPython(),
    [
      '-c',
      `import pikepdf; from pikepdf import Dictionary, Name
from workpaper_engine import session_store
pdf = pikepdf.Pdf.new()
pg = pdf.add_blank_page(page_size=(612, 792))
font = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
pg.Resources = Dictionary(Font=Dictionary(F1=font))
pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (Original audit narrative line one.) Tj 1 0 0 1 72 685 Tm (Original audit narrative line two.) Tj ET')
pdf.save(${JSON.stringify(srcPdf)})
session_store.embed_session(pdf, {
    "formatVersion": 14,
    "pages": [{"id": "evidence-page", "status": "prepared"}],
    "tapes": [{
        "id": "evidence-tape", "page": "evidence-page", "totalCents": 4200,
        "entries": [{"op": "+", "amount": "42.00", "cents": 4200,
                     "source": {"page": "evidence-page", "text": "42.00", "rect": [0.10, 0.09, 0.45, 0.15]}}],
    }],
})
pdf.save(${JSON.stringify(linkedPdf)})`
    ],
    { cwd: path.join(REPO, 'engine'), encoding: 'utf-8' }
  )
  assert.equal(genRes.status, 0, genRes.stderr)

  const bundleOut = path.join(root, 'native-editor-main.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/main/native-editor.ts', import.meta.url))],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    outfile: bundleOut,
    external: ['electron'],
    logLevel: 'silent'
  })

  const handlers = new Map()
  const Module = require('node:module')
  const origLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') {
      return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) } }
    }
    return origLoad.call(this, name, parent, isMain)
  }
  const { registerNativeEditorIpc } = require(bundleOut)
  Module._load = origLoad

  const applied = []
  let saveDialogCalls = 0
  let chooseSave = async () => ({ canceled: true })
  const handoffFile = path.join(root, 'native-editor-handoffs.json')
  process.env.WPT_NATIVE_EDITOR_HANDOFF_FILE = handoffFile
  // Test seams on the engine boundary: reshape a successful preview reply, or hold an apply before it reaches the engine.
  const engineHooks = { previewReply: null, beforeApply: null }
  registerNativeEditorIpc({
    assertTrusted: () => {},
    runEngine: async (cmd) => {
      if (cmd.cmd === 'native_edit_apply') {
        applied.push(cmd)
        if (engineHooks.beforeApply) await engineHooks.beforeApply(cmd)
      }
      const reply = runPythonEngine(cmd)
      if (cmd.cmd === 'native_edit_preview' && reply.ok && engineHooks.previewReply) {
        return { ...reply, result: engineHooks.previewReply(reply.result) }
      }
      return reply
    },
    dialog: {
      showOpenDialog: async () => ({ canceled: true, filePaths: [] }),
      showSaveDialog: async () => {
        saveDialogCalls += 1
        return chooseSave()
      }
    },
    readApprovedRoots: async () => [root],
    defaultDir: async () => root,
    hiddenDevTest: true
  })

  const event = { sender: Object.assign(new EventEmitter(), { id: 1 }) }
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = srcPdf
  const picked = await handlers.get('nativeEditor:choosePdf')(event)
  assert.ok(picked && picked.sourceId)

  const insp = await handlers.get('nativeEditor:inspect')(event, picked.sourceId, 0)
  assert.equal(insp.pageCount, 1)
  assert.equal(insp.page.paragraphs.length, 1)
  const paraId = insp.page.paragraphs[0].id

  const ops = [
    { kind: 'replace_paragraph', paragraphId: paraId, text: 'Reflowed audit memo across clear lines.', allowExpandIntoClearSpace: true },
    { kind: 'insert_textbox', spec: { text: 'Note: Verified', bbox: [72, 220, 260, 270], fontFamily: 'Liberation Sans', fontSizePt: 11 } },
    { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [72, 320, 200, 380], strokeRgb: [0.1, 0.2, 0.7], lineWidth: 1.5 } }
  ]
  const prev = await handlers.get('nativeEditor:preview')(event, picked.sourceId, 0, insp.sha256, ops)
  assert.ok(prev.previewId)
  assert.ok(prev.afterPngDataUrl.startsWith('data:image/png;base64,'))

  // Tampered operation rejected by preview pin
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outPdf1
  await assert.rejects(
    handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, [ops[0]], prev.previewId),
    /Preview is stale/
  )

  const saved = await handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, ops, prev.previewId)
  assert.equal(saved.output, outPdf1)
  assert.equal(Object.hasOwn(applied.at(-1), 'acknowledgeEvidenceImpact'), false)
  // Ordinary Save forwards the digest the engine reported at Preview, distinct from the saved file's digest.
  assert.match(prev.editedSha256, /^[0-9a-f]{64}$/)
  assert.equal(applied.at(-1).expectedEditedSha256, prev.editedSha256)
  assert.equal(saved.editedSha256, prev.editedSha256)
  assert.notEqual(saved.outputSha256, saved.editedSha256)

  // Continue editing saved copy
  const cont = await handlers.get('nativeEditor:continueCopy')(event, picked.sourceId, saved.continueId)
  assert.equal(cont.sha256, saved.outputSha256)
  const insp2 = await handlers.get('nativeEditor:inspect')(event, cont.sourceId, 0, cont.sha256)
  assert.equal(insp2.page.textBoxes.length, 1)

  // Apply one more edit on continued copy
  const prev2 = await handlers.get('nativeEditor:preview')(
    event,
    cont.sourceId,
    0,
    cont.sha256,
    [{ kind: 'update_textbox', objectId: insp2.page.textBoxes[0].id, patch: { text: 'Note: Re-edited' } }]
  )
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outPdf2
  const saved2 = await handlers.get('nativeEditor:apply')(
    event,
    cont.sourceId,
    0,
    cont.sha256,
    [{ kind: 'update_textbox', objectId: insp2.page.textBoxes[0].id, patch: { text: 'Note: Re-edited' } }],
    prev2.previewId,
    true
  )
  assert.equal(saved2.output, outPdf2)
  assert.equal(Object.hasOwn(applied.at(-1), 'acknowledgeEvidenceImpact'), false)

  // Mutate outPdf1 on disk and verify continueCopy rejects stale copy
  const bytes1 = await readFile(outPdf1)
  await writeFile(outPdf1, Buffer.concat([bytes1, Buffer.from('\n% altered\n')]))
  await assert.rejects(
    handlers.get('nativeEditor:continueCopy')(event, picked.sourceId, saved.continueId),
    /changed after it was saved/
  )

  // Single-use previewId replay must fail cleanly after commit
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = path.join(root, 'replay-should-fail.pdf')
  await assert.rejects(
    handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, ops, prev.previewId),
    /Preview/
  )

  // P0-2: Image bytes snapshotted/pinned at chooseImage; changing file on disk after preview MUST reject apply with zero output
  const imgPng = path.join(root, 'swap_test.png')
  const imgGen = spawnSync(
    buildPython(),
    ['-c', `from PIL import Image; Image.new('RGB',(16,16),(255,0,0)).save(${JSON.stringify(imgPng)},'PNG')`],
    { encoding: 'utf-8' }
  )
  assert.equal(imgGen.status, 0, imgGen.stderr)
  process.env.WPT_TEST_NATIVE_EDIT_IMAGE = imgPng
  const pickedImg = await handlers.get('nativeEditor:chooseImage')(event, picked.sourceId)
  assert.ok(pickedImg && pickedImg.imageId)
  const imgOps = [{ kind: 'insert_image', imageId: pickedImg.imageId, spec: { bbox: [72, 420, 112, 460] } }]
  const imgPrev = await handlers.get('nativeEditor:preview')(event, picked.sourceId, 0, insp.sha256, imgOps)
  // Overwrite imgPng on disk with blue after preview -> apply MUST refuse!
  spawnSync(
    buildPython(),
    ['-c', `from PIL import Image; Image.new('RGB',(16,16),(0,0,255)).save(${JSON.stringify(imgPng)},'PNG')`],
    { encoding: 'utf-8' }
  )
  const outSwapFail = path.join(root, 'swap-should-fail.pdf')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outSwapFail
  await assert.rejects(
    handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, imgOps, imgPrev.previewId),
    /changed|Preview is stale|PREVIEW_MISMATCH/i
  )
  delete process.env.WPT_TEST_NATIVE_EDIT_IMAGE

  // Use a real binder with an overlapping tape operand and the normal save dialog seam.
  delete process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = linkedPdf
  const linked = await handlers.get('nativeEditor:choosePdf')(event)
  const linkedInsp = await handlers.get('nativeEditor:inspect')(event, linked.sourceId, 0)
  const linkedBefore = await readFile(linkedPdf)
  const linkedOps = [{ ...ops[0], paragraphId: linkedInsp.page.paragraphs[0].id }]
  const previewLinked = () => handlers.get('nativeEditor:preview')(event, linked.sourceId, 0, linkedInsp.sha256, linkedOps)
  const linkedPreview = await previewLinked()
  const links = [{ kind: 'tape-operand', tapeId: 'evidence-tape', rowIndex: 0, text: '42.00' }]
  assert.deepEqual(linkedPreview.evidenceImpact.invalidatedLinks, links)
  // The main-process pin must be independent of the preview response shown by the renderer.
  linkedPreview.evidenceImpact.invalidatedLinks = []
  const applyLinked = (ack, { operations = linkedOps, previewId = linkedPreview.previewId } = {}) =>
    handlers.get('nativeEditor:apply')(event, linked.sourceId, 0, linkedInsp.sha256, operations, previewId, ack)
  const linkedOut = path.join(root, 'linked-edited.pdf')
  const priorApplyCount = applied.length
  for (const ack of [undefined, false, null, 1, 'true', { acknowledgeEvidenceImpact: true }]) {
    await assert.rejects(applyLinked(ack), /Acknowledge that affected evidence links must be re-verified/)
  }
  await assert.rejects(applyLinked(true, { operations: [{ ...linkedOps[0], text: 'Changed edit.' }] }), /Preview is stale/)
  await assert.rejects(applyLinked(true, { previewId: prev.previewId }), /Preview is stale/)
  assert.equal(saveDialogCalls, 0)
  assert.equal(applied.length, priorApplyCount)
  await assert.rejects(readFile(linkedOut), { code: 'ENOENT' })

  assert.equal(await applyLinked(true), null)
  assert.equal(saveDialogCalls, 1)
  assert.equal(applied.length, priorApplyCount)
  chooseSave = async () => {
    await handlers.get('nativeEditor:cancelPreview')(event, linked.sourceId)
    return { canceled: false, filePath: linkedOut }
  }
  await assert.rejects(applyLinked(true), /Preview was cancelled or superseded/)
  assert.equal(applied.length, priorApplyCount)
  await assert.rejects(readFile(linkedOut), { code: 'ENOENT' })

  const refreshed = await previewLinked()
  await assert.rejects(applyLinked(undefined, { previewId: refreshed.previewId }), /Acknowledge/)
  chooseSave = async () => ({ canceled: false, filePath: linkedOut })
  const savedLinked = await applyLinked(true, { previewId: refreshed.previewId })
  assert.equal(savedLinked.output, linkedOut)
  assert.deepEqual(savedLinked.evidenceImpact.invalidatedLinks, links)
  assert.equal(applied.length, priorApplyCount + 1)
  assert.equal(applied.at(-1).acknowledgeEvidenceImpact, true)
  const awayOps = [ops[2]]
  const awayPreview = await handlers.get('nativeEditor:preview')(event, linked.sourceId, 0, linkedInsp.sha256, awayOps)
  assert.equal(awayPreview.evidenceImpact.pageLinkedCount, 1)
  assert.deepEqual(awayPreview.evidenceImpact.invalidatedLinks, [])
  const awayOut = path.join(root, 'linked-clear-space.pdf')
  chooseSave = async () => ({ canceled: false, filePath: awayOut })
  const savedAway = await applyLinked(undefined, { operations: awayOps, previewId: awayPreview.previewId })
  assert.equal(savedAway.output, awayOut)
  assert.equal(Object.hasOwn(applied.at(-1), 'acknowledgeEvidenceImpact'), false)
  assert.deepEqual(await readFile(linkedPdf), linkedBefore)

  // A character the PDF's font lacks comes back as a question, and nothing is drawn until it is answered.
  const arrowOps = [{ kind: 'replace_paragraph', paragraphId: linkedOps[0].paragraphId, text: 'Audit → done.' }]
  const askFont = (operations) =>
    handlers.get('nativeEditor:preview')(event, linked.sourceId, 0, linkedInsp.sha256, operations)
  const asked = await askFont(arrowOps)
  assert.deepEqual(asked, {
    fontQuestion: {
      operationIndex: 0,
      parts: [{ fontName: 'Helvetica', characters: ['→'], wholeText: false }],
      candidates: asked.fontQuestion.candidates
    }
  })
  assert.ok(asked.fontQuestion.candidates.includes('Liberation Sans'))
  const allowed = await askFont([{ ...arrowOps[0], approvedSubstitution: 'Liberation Sans' }])
  assert.deepEqual(allowed.results[0].fontSubstitutions, [{ substitutionFont: 'LiberationSans', characters: '→' }])

  // Edited-digest pin: Save is bound to the digest the engine reported at Preview, never to renderer input.
  const pinOps = [ops[2]]
  const hex64 = /^[0-9a-f]{64}$/
  const wrongDigest = 'a'.repeat(64)
  const pinOut = (name) => path.join(root, name)
  const pinPreview = () => handlers.get('nativeEditor:preview')(event, picked.sourceId, 0, insp.sha256, pinOps)
  const pinApply = (previewId, ...rendererExtras) =>
    handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, pinOps, previewId, undefined, ...rendererExtras)
  const forgeDigest = (digest) => (reply) => {
    const forged = { ...reply }
    if (digest === undefined) delete forged.editedSha256
    else forged.editedSha256 = digest
    return forged
  }
  const useSaveTarget = (filePath) => {
    chooseSave = async () => ({ canceled: false, filePath })
  }

  // Control: an unforged Preview then Save forwards the pinned digest and ignores extra renderer arguments.
  const pinGood = await pinPreview()
  assert.match(pinGood.editedSha256, hex64)
  useSaveTarget(pinOut('pin-ok.pdf'))
  let before = applied.length
  const pinSaved = await pinApply(pinGood.previewId, 'b'.repeat(64))
  assert.equal(applied.length, before + 1)
  assert.equal(applied.at(-1).expectedEditedSha256, pinGood.editedSha256)
  assert.equal(pinSaved.editedSha256, pinGood.editedSha256)
  assert.notEqual(pinSaved.outputSha256, pinSaved.editedSha256)
  assert.equal(pinSaved.output, pinOut('pin-ok.pdf'))

  // A digest smuggled inside the operations is rejected by the strict schema before anything else.
  await assert.rejects(
    handlers.get('nativeEditor:apply')(
      event, picked.sourceId, 0, insp.sha256, [{ ...pinOps[0], expectedEditedSha256: 'c'.repeat(64) }], pinGood.previewId
    ),
    /expectedEditedSha256/
  )

  // Missing or malformed engine digests refuse Save and drop any earlier pin. No dialog, engine apply or file follows.
  const invalidDigests = [
    undefined, null, '', 'abc', 'g'.repeat(64), 'a'.repeat(63), 'a'.repeat(65),
    ` ${'a'.repeat(64)}`, `${'a'.repeat(64)}\n`, 12345, ['a'.repeat(64)], { digest: 'a'.repeat(64) }
  ]
  const invalidOut = pinOut('pin-invalid.pdf')
  useSaveTarget(invalidOut)
  for (const bad of invalidDigests) {
    const earlier = await pinPreview()
    engineHooks.previewReply = forgeDigest(bad)
    try {
      await assert.rejects(pinPreview(), /cannot be verified for saving/)
    } finally {
      engineHooks.previewReply = null
    }
    const dialogsBefore = saveDialogCalls
    before = applied.length
    await assert.rejects(pinApply(earlier.previewId), /Preview is stale/)
    assert.equal(saveDialogCalls, dialogsBefore)
    assert.equal(applied.length, before)
    await assert.rejects(readFile(invalidOut), { code: 'ENOENT' })
  }

  // Control: an upper-case digest is still a valid SHA-256 and is pinned in lower case.
  engineHooks.previewReply = (reply) => ({ ...reply, editedSha256: reply.editedSha256.toUpperCase() })
  const upperPreview = await pinPreview()
  engineHooks.previewReply = null
  useSaveTarget(pinOut('pin-upper.pdf'))
  await pinApply(upperPreview.previewId)
  assert.equal(applied.at(-1).expectedEditedSha256, upperPreview.editedSha256.toLowerCase())

  // Saved pixels drifting from what was previewed (the changed-fonts case): engine refuses, nothing is written,
  // only that preview is dropped, and a fresh Preview recovers.
  engineHooks.previewReply = forgeDigest(wrongDigest)
  const drifted = await pinPreview()
  engineHooks.previewReply = null
  const driftOut = pinOut('pin-drift.pdf')
  useSaveTarget(driftOut)
  before = applied.length
  await assert.rejects(pinApply(drifted.previewId), /Nothing was saved\. Preview again/)
  assert.equal(applied.length, before + 1)
  assert.equal(applied.at(-1).expectedEditedSha256, wrongDigest)
  await assert.rejects(readFile(driftOut), { code: 'ENOENT' })
  const dialogsAfterDrift = saveDialogCalls
  await assert.rejects(pinApply(drifted.previewId), /Preview is stale/)
  assert.equal(saveDialogCalls, dialogsAfterDrift)
  assert.equal(applied.length, before + 1)
  const recovered = await pinPreview()
  assert.notEqual(recovered.editedSha256, wrongDigest)
  useSaveTarget(pinOut('pin-recovered.pdf'))
  const recoveredSaved = await pinApply(recovered.previewId)
  assert.equal(recoveredSaved.output, pinOut('pin-recovered.pdf'))
  assert.equal(applied.at(-1).expectedEditedSha256, recovered.editedSha256)
  assert((await readFile(pinOut('pin-recovered.pdf'))).length > 0)

  // Race: a late refusal of an older Save must not invalidate a newer Preview made while it was in flight.
  engineHooks.previewReply = forgeDigest(wrongDigest)
  const older = await pinPreview()
  engineHooks.previewReply = null
  let releaseEngine
  let engineReached
  const gate = new Promise((resolve) => { releaseEngine = resolve })
  const atEngine = new Promise((resolve) => { engineReached = resolve })
  engineHooks.beforeApply = async () => {
    engineReached()
    await gate
  }
  const raceOut = pinOut('pin-race.pdf')
  useSaveTarget(raceOut)
  const lateOutcome = assert.rejects(pinApply(older.previewId), /Nothing was saved\. Preview again/)
  await atEngine
  engineHooks.beforeApply = null
  const newer = await pinPreview()
  releaseEngine()
  await lateOutcome
  await assert.rejects(readFile(raceOut), { code: 'ENOENT' })
  useSaveTarget(pinOut('pin-race-ok.pdf'))
  const raceSaved = await pinApply(newer.previewId)
  assert.equal(raceSaved.output, pinOut('pin-race-ok.pdf'))
  assert.equal(applied.at(-1).expectedEditedSha256, newer.editedSha256)

  // ED-9 Handoff queue lifecycle: fresh desktop preview -> tampered digest refusal -> human ack & approve
  const handoffOut = path.join(root, 'handoff-approved.pdf')
  const handoffItem = {
    id: 'nehoff_ipc_test1',
    sourcePath: linkedPdf,
    sourceSha256: linkedInsp.sha256,
    pageIndex: 0,
    outputPath: handoffOut,
    imagePaths: {},
    operations: linkedOps,
    inputHashes: { [linkedPdf]: linkedInsp.sha256 },
    willChange: ['Page 1: replace_paragraph'],
    potentialLosses: ['1 linked evidence reference(s) overlap edit'],
    warnings: ['Edit overlaps 1 linked accounting evidence item(s).'],
    requiredConfirmations: ['acknowledge_evidence_impact'],
    reason: 'Review linked edit proposal',
    proposedAt: new Date().toISOString(),
    status: 'pending'
  }
  await writeFile(handoffFile, JSON.stringify([handoffItem], null, 2), 'utf-8')
  const hViews = await handlers.get('nativeEditor:handoffList')(event)
  assert.equal(hViews.length, 1)
  assert(hViews[0].approvalDigest, 'Expected approvalDigest on handoff view')
  assert.equal(hViews[0].invalidatedLinkCount, 1)
  // EDR-13: handoff preview metadata + images
  assert.equal(hViews[0].sourceName, 'linked.pdf')
  assert.equal(hViews[0].sourcePath, linkedPdf)
  assert.equal(hViews[0].outputName, 'handoff-approved.pdf')
  assert.ok(Array.isArray(hViews[0].operationSummaries) && hViews[0].operationSummaries[0].includes('replace_paragraph'))
  assert.ok(String(hViews[0].beforePngDataUrl || '').startsWith('data:image/png;base64,'))
  assert.ok(String(hViews[0].afterPngDataUrl || '').startsWith('data:image/png;base64,'))

  const badDigest = await handlers.get('nativeEditor:handoffResolve')(
    event, 'nehoff_ipc_test1', 'approved', '', '0'.repeat(64), true
  )
  assert.equal(badDigest.ok, false)
  assert.match(badDigest.error, /PROPOSAL_TAMPERED/)

  const missingAck = await handlers.get('nativeEditor:handoffResolve')(
    event, 'nehoff_ipc_test1', 'approved', '', hViews[0].approvalDigest, false
  )
  assert.equal(missingAck.ok, false)
  assert.match(missingAck.error, /CONFIRMATION_REQUIRED/)

  // Tamper stored record on disk AFTER preview -> approval MUST fail
  const tampered = [{ ...handoffItem, reason: 'Tampered reason' }]
  await writeFile(handoffFile, JSON.stringify(tampered, null, 2), 'utf-8')
  const tamperedRes = await handlers.get('nativeEditor:handoffResolve')(
    event, 'nehoff_ipc_test1', 'approved', '', hViews[0].approvalDigest, true
  )
  assert.equal(tamperedRes.ok, false)
  assert.match(tamperedRes.error, /PROPOSAL_TAMPERED/)
  await assert.rejects(readFile(handoffOut), { code: 'ENOENT' })

  // Restore exact proposal, re-list, and approve cleanly
  await writeFile(handoffFile, JSON.stringify([handoffItem], null, 2), 'utf-8')
  const hViews2 = await handlers.get('nativeEditor:handoffList')(event)
  const approvedRes = await handlers.get('nativeEditor:handoffResolve')(
    event, 'nehoff_ipc_test1', 'approved', 'Checked', hViews2[0].approvalDigest, true
  )
  assert.equal(approvedRes.ok, true, approvedRes.error)
  assert.equal(approvedRes.output, handoffOut)
  assert((await readFile(handoffOut)).length > 0)

  // EDR-13: interrupted handoff can be dismissed cleanly
  const intItem = { ...handoffItem, id: 'nehoff_ipc_interrupted', status: 'interrupted', outputPath: path.join(root, 'never.pdf') }
  await writeFile(handoffFile, JSON.stringify([intItem], null, 2), 'utf-8')
  const dismissed = await handlers.get('nativeEditor:handoffResolve')(event, 'nehoff_ipc_interrupted', 'dismiss')
  assert.equal(dismissed.ok, true, dismissed.error)
  assert.equal(dismissed.item.status, 'dismissed')

  // EDR-15: Engine itself refuses an output path swapped via symlink outside approved_output_roots
  if (process.platform !== 'win32') {
    const outsideDir = await realpath(await mkdtemp(path.join(tmpdir(), 'wpt-native-editor-outside-')))
    try {
      const symSub = path.join(root, 'sym-out')
      await symlink(outsideDir, symSub)
      const escapedOut = path.join(symSub, 'escaped.pdf')
      const previewOnly = runPythonEngine({
        cmd: 'native_edit_preview',
        path: srcPdf,
        expectedSha256: insp.sha256,
        pageIndex: 0,
        operations: [ops[0]]
      })
      assert.equal(previewOnly.ok, true, previewOnly.error)
      const applyEsc = runPythonEngine({
        cmd: 'native_edit_apply',
        path: srcPdf,
        expectedSha256: insp.sha256,
        pageIndex: 0,
        operations: [ops[0]],
        previewId: previewOnly.result.previewId,
        output: escapedOut,
        approved_output_roots: [root],
        actor: 'agent'
      })
      assert.equal(applyEsc.ok, false)
      assert.match(String(applyEsc.error || ''), /PATH_OUTSIDE_ROOT/)
      await assert.rejects(readFile(path.join(outsideDir, 'escaped.pdf')), { code: 'ENOENT' })
    } finally {
      await rm(outsideDir, { recursive: true, force: true })
    }
  }

  console.log('verify-native-editor-ipc: PASS')
} finally {
  delete process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF
  delete process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS
  delete process.env.WPT_NATIVE_EDITOR_HANDOFF_FILE
  await rm(root, { recursive: true, force: true })
}
