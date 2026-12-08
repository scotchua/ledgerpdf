/**
 * Headless main-process checks for "Use binder page's original PDF" in Edit a copy.
 * Two same-named three-page PDFs carry the same printed amounts, so only the
 * grant, the file's bytes and the physical page can tell them apart.
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdir, mkdtemp, readFile, rename, rm, symlink, writeFile } from 'node:fs/promises'
import { realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
// Deliberately not canonicalized: the ordinary (possibly aliased) temp root is the chosen
// spelling, so the engine's native canonical path can differ from every path chosen below.
const root = await mkdtemp(path.join(tmpdir(), 'wpt-edit-original-'))
const native = (file) => realpathSync.native(file)
const handlers = new Map()
const sender = Object.assign(new EventEmitter(), { id: 1 })
const event = { sender }
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex')
const engineCalls = []
let engineHook = null
let resultPatch = null
let dialogCalls = 0
let nativeDialogs = 0
let nextPick = null

try {
  const mainBundle = path.join(root, 'edit-copy-main.cjs')
  const findBundle = path.join(root, 'binder-find-main.cjs')
  await Promise.all([
    build({ entryPoints: [fileURLToPath(new URL('../src/main/edit-copy.ts', import.meta.url))], bundle: true,
      platform: 'node', format: 'cjs', outfile: mainBundle, external: ['electron'], logLevel: 'silent' }),
    build({ entryPoints: [fileURLToPath(new URL('../src/main/binder-find.ts', import.meta.url))], bundle: true,
      platform: 'node', format: 'cjs', outfile: findBundle, logLevel: 'silent' })
  ])
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) } }
    return originalLoad.call(this, name, parent, isMain)
  }
  // The exact boundary the app uses, not a copy of it.
  const { registerEditCopyIpc, authorizeNativeOriginal } = require(mainBundle)
  const { authorizeBinderFindSource } = require(findBundle)
  Module._load = originalLoad

  // Same two-page-index fixtures, same duplicate amounts, different bytes and folders.
  const pageText = (who, page) => `${who} page ${page} amount 1,250.00 and 1,250.00`
  const pdfBytes = (who) => Buffer.from(`%PDF-1.7\n${[1, 2, 3].map((n) => pageText(who, n)).join('\n')}\n`)
  const folderA = path.join(root, 'clientA')
  const folderB = path.join(root, 'clientB')
  await Promise.all([mkdir(folderA), mkdir(folderB)])
  const fileA = path.join(folderA, 'Statement.pdf')
  const fileB = path.join(folderB, 'Statement.pdf')
  await writeFile(fileA, pdfBytes('A'))
  await writeFile(fileB, pdfBytes('B'))
  const shaA = sha(pdfBytes('A'))
  const shaB = sha(pdfBytes('B'))
  assert.notEqual(shaA, shaB)

  // The same grant bookkeeping the main process keeps (index.ts authorizeOpenedInput).
  const allowedInputs = new Set()
  const openedInputCanonical = new Map()
  const agentSessionCanonical = new Map()
  const grant = (file) => {
    const abs = path.resolve(file)
    allowedInputs.add(abs)
    openedInputCanonical.set(abs, realpathSync(abs))
  }
  const workingCopies = new Set()
  const manual = path.join(folderA, 'Manual.pdf')
  await writeFile(manual, pdfBytes('M'))

  // The shared grant check returns the grant's own (legacy) spelling. Where a symlink can be
  // made, hand the boundary a different spelling of the same file, as a Windows short path
  // would be, so the engine must still receive the native canonical path.
  const nativeRoot = native(root)
  const legacyLink = path.join(root, 'legacy-spelling')
  let legacySpelling = false
  try {
    await symlink(nativeRoot, legacyLink, 'dir')
    legacySpelling = true
  } catch (error) {
    if (!(process.platform === 'win32' && error && error.code === 'EPERM')) throw error
    console.log('verify-edit-copy-original-ipc: legacy spelling case unavailable (symlink creation not permitted on this Windows account)')
  }
  const legacyOf = (file) => legacySpelling && file.startsWith(nativeRoot + path.sep)
    ? path.join(legacyLink, file.slice(nativeRoot.length + 1)) : file
  const authorize = (candidate) => legacyOf(authorizeBinderFindSource(candidate, {
    allowedInputs, openedInputCanonical, agentSessionCanonical: new Map(), currentAgentRoots: []
  }))

  registerEditCopyIpc({
    assertTrusted: () => {}, hiddenDevTest: true, defaultDir: async () => root,
    // A native dialog opens only when a test scripted the person's choice for it.
    dialog: { showOpenDialog: async () => {
      ++dialogCalls
      const scripted = nextPick
      nextPick = null
      if (scripted === 'throw') throw Error('picker failed')
      if (!scripted) throw Error('unexpected dialog')
      return scripted
    }, showSaveDialog: async () => { throw Error('unexpected dialog') } },
    authorizeOriginal: authorize,
    isActiveWorkingCopy: (canonical) => workingCopies.has(canonical),
    runEngine: async (command) => {
      engineCalls.push(command)
      if (engineHook) await engineHook(command)
      if (command.cmd !== 'edit_copy_targets') throw Error('unexpected command')
      const bytes = await readFile(command.path)
      const digest = sha(bytes)
      if (command.expectedSha256 && command.expectedSha256 !== digest)
        return { ok: false, error: 'The source changed. Reopen it before editing a copy.' }
      const count = bytes.toString().includes('Tagged') ? 0 : 3
      if (!count) return { ok: false, error: 'Tagged PDFs cannot be edited as a copy.' }
      if (!Number.isInteger(command.pageIndex) || command.pageIndex < 0 || command.pageIndex >= count)
        return { ok: false, error: 'Choose an existing source page.' }
      const which = bytes.toString().includes('B page') ? 'B' : bytes.toString().includes('A page') ? 'A' : 'M'
      return { ok: true, result: { sha256: digest, pageCount: count, pageIndex: command.pageIndex,
        targets: [{ id: `${which}-${command.pageIndex}`, text: '1,250.00', rect: [0, 0, 1, 1] }],
        targetCount: 1, capped: false, ...resultPatch } }
    }
  })
  const call = (channel, ...args) => handlers.get(`editCopy:${channel}`)(event, ...args)
  const claim = (file, sourceIndex, digest, pageCount = 3) => ({ path: file, sha256: digest, pageCount, sourceIndex })
  const unchanged = async () => {
    assert.deepEqual(await readFile(fileA), pdfBytes('A'), 'original A was modified')
    assert.deepEqual(await readFile(fileB), pdfBytes('B'), 'original B was modified')
  }
  const refuses = async (request, why, label) => {
    const before = engineCalls.length
    await assert.rejects(() => call('openOriginal', request), why, label)
    return before
  }

  // The ordinary file chooser still works and still starts from its own selection.
  process.env.WPT_DEV_EDIT_COPY_SOURCE = manual
  const chosen = await call('open')
  assert.equal(chosen.name, 'Manual.pdf')
  assert.equal('pageIndex' in chosen, false, 'ordinary chooser must not carry a physical page')
  const manualTargets = await call('targets', chosen.sourceId, 0)
  assert.equal(manualTargets.targets[0].id, 'M-0')

  // Not granted: a path alone, a basename, or a binder claim never opens anything.
  await refuses(claim(fileB, 1, shaB), /not opened from your computer/, 'ungranted path was accepted')
  await refuses(claim('Statement.pdf', 1, shaB), /no verified original/, 'basename accepted')
  await refuses(claim(path.join('clientB', 'Statement.pdf'), 1, shaB), /no verified original/, 'relative path accepted')
  // A live agent grant is not a person's input grant.
  agentSessionCanonical.set(fileB, fileB)
  allowedInputs.add(fileB)
  await refuses(claim(fileB, 1, shaB), /not opened from your computer/, 'agent-only grant accepted')
  allowedInputs.delete(fileB)
  agentSessionCanonical.clear()
  assert.equal(engineCalls.filter((c) => c.path === fileB || c.path === native(fileB)).length, 0,
    'engine read an ungranted original')
  // The earlier manual selection survived every refusal.
  assert.equal((await call('targets', chosen.sourceId, 0)).targets[0].id, 'M-0')

  // Normal: the second same-named file, at its physical page two.
  grant(fileA)
  grant(fileB)
  const second = await call('openOriginal', claim(fileB, 1, shaB))
  assert.equal(second.name, 'Statement.pdf')
  assert.equal(second.folder, folderB, 'display folder must keep the chosen spelling')
  assert.equal(second.pageIndex, 1)
  assert.equal(second.pageCount, 3)
  assert.equal(second.sha256, shaB)
  const secondTargets = await call('targets', second.sourceId, second.pageIndex, second.sha256)
  assert.equal(secondTargets.targets[0].id, 'B-1', 'edited source is not the second same-named file at page two')
  // The engine reads the native canonical path of the granted file, never the legacy grant spelling.
  assert.equal(engineCalls.at(-1).path, native(fileB))
  if (legacySpelling) {
    assert.notEqual(legacyOf(native(fileB)), native(fileB), 'the legacy spelling did not differ')
    assert.notEqual(engineCalls.at(-1).path, legacyOf(native(fileB)), 'engine received the legacy grant spelling')
  }
  assert.equal(engineCalls.at(-1).pageIndex, 1)
  // The prior manual id is gone; a stale id cannot reach the new original.
  await assert.rejects(() => call('targets', chosen.sourceId, 0), /Select the saved PDF again/)

  // The first same-named file at the same index resolves to A, never B.
  const firstOriginal = await call('openOriginal', claim(fileA, 1, shaA))
  assert.equal(firstOriginal.folder, folderA)
  assert.equal((await call('targets', firstOriginal.sourceId, 1, shaA)).targets[0].id, 'A-1')
  await assert.rejects(() => call('targets', second.sourceId, 1), /Select the saved PDF again/)

  // A first-page claim is physical page one, not page two of the binder.
  const firstPage = await call('openOriginal', claim(fileB, 0, shaB))
  assert.equal(firstPage.pageIndex, 0)

  // The fingerprint is bound to the file: A's digest never opens B, and the reverse.
  const crossed = await refuses(claim(fileB, 1, shaA), /changed since it was added/, 'wrong fingerprint accepted')
  assert.equal(engineCalls.length, crossed, 'engine ran after fingerprint mismatch')
  await refuses(claim(fileA, 1, shaB), /changed since it was added/)

  // Altered records: indexes and page counts outside the PDF.
  for (const bad of [claim(fileB, 3, shaB), claim(fileB, -1, shaB), claim(fileB, 1.5, shaB),
    claim(fileB, 1, shaB, 0), claim(fileB, '1', shaB), claim(fileB, 1, 'not-a-digest'), null, 'text', {}]) {
    await refuses(bad, /no verified original/, `accepted ${JSON.stringify(bad)}`)
  }
  await refuses(claim(fileB, 1, shaB, 4), /no longer matches the binder/, 'wrong page count accepted')
  await refuses(claim(fileB, 4, shaB, 5), /Choose an existing source page/, 'out-of-range page accepted')

  // Non-PDF granted source.
  const sheet = path.join(folderA, 'Statement.xlsx')
  await writeFile(sheet, 'not a pdf')
  grant(sheet)
  await refuses(claim(sheet, 0, sha('not a pdf'), 1), /does not come from a PDF/)
  // A PDF-named file that is really a granted image-type extension is also refused by extension.
  const renamed = path.join(folderA, 'Statement.pdf.png')
  await writeFile(renamed, pdfBytes('A'))
  grant(renamed)
  await refuses(claim(renamed, 0, shaA), /does not come from a PDF/)

  // Reopened binder working PDF and private staging paths are never originals.
  const working = path.join(folderA, 'binder-working.pdf')
  await writeFile(working, pdfBytes('A'))
  grant(working)
  workingCopies.add(native(working))
  await refuses(claim(working, 1, shaA), /binder’s own working PDF/)
  const stageDir = path.join(root, '.ledgerpdf-edit-copy-test')
  await mkdir(stageDir)
  const stage = path.join(stageDir, 'draft.pdf')
  await writeFile(stage, pdfBytes('A'))
  grant(stage)
  await refuses(claim(stage, 1, shaA), /binder’s own working PDF/)

  // Unsupported PDFs keep the editor's usual explanation.
  const tagged = path.join(folderA, 'Tagged.pdf')
  await writeFile(tagged, Buffer.from('%PDF-1.7\nTagged\n'))
  grant(tagged)
  await refuses(claim(tagged, 0, sha(Buffer.from('%PDF-1.7\nTagged\n')), 3), /Tagged PDFs cannot be edited as a copy/)

  // Changed files: edited in place, replaced, moved, or removed after being granted.
  const changing = path.join(folderB, 'Changing.pdf')
  await writeFile(changing, pdfBytes('B'))
  grant(changing)
  await writeFile(changing, Buffer.concat([pdfBytes('B'), Buffer.from('%edited\n')]))
  await refuses(claim(changing, 1, shaB), /changed since it was added/, 'edited file accepted')
  await writeFile(changing, pdfBytes('B'))
  const swapSource = path.join(folderB, 'Swap.pdf')
  const swapTarget = path.join(folderB, 'SwapTarget.pdf')
  await writeFile(swapSource, pdfBytes('B'))
  await writeFile(swapTarget, pdfBytes('A'))
  grant(swapSource)
  await rename(swapTarget, swapSource)
  await refuses(claim(swapSource, 1, shaB), /changed since it was added|moved or was replaced/, 'replaced file accepted')
  const vanishing = path.join(folderB, 'Vanishing.pdf')
  await writeFile(vanishing, pdfBytes('B'))
  grant(vanishing)
  await rm(vanishing)
  await refuses(claim(vanishing, 1, shaB), /not opened from your computer|no longer available/)

  // A grant keyed to a path that now resolves elsewhere (symlink swap) is refused.
  const linked = path.join(folderB, 'Linked.pdf')
  await writeFile(linked, pdfBytes('B'))
  grant(linked)
  await rm(linked)
  let symlinkMade = false
  try {
    await symlink(fileA, linked)
    symlinkMade = true
  } catch (error) {
    // Only ordinary Windows permissions may make symlinks unavailable; anything else fails.
    if (!(process.platform === 'win32' && error && error.code === 'EPERM')) throw error
    console.log('verify-edit-copy-original-ipc: symlink swap case unavailable (symlink creation not permitted on this Windows account); refusal of the removed path still checked')
  }
  if (symlinkMade) await refuses(claim(linked, 1, shaA), /not opened from your computer/, 'symlink swap accepted')
  else await refuses(claim(linked, 1, shaB), /not opened from your computer|no longer available/, 'removed granted path accepted')

  // The file changes while the engine reads it: no selection is created.
  const racing = path.join(folderB, 'Racing.pdf')
  await writeFile(racing, pdfBytes('B'))
  grant(racing)
  const racingSha = sha(pdfBytes('B'))
  // The engine is handed the native canonical path, which may be spelled unlike `racing`.
  const racingNative = native(racing)
  let replaced = 0
  engineHook = async (command) => {
    if (command.path === racingNative) {
      const replacement = path.join(folderB, 'Racing.new')
      await writeFile(replacement, pdfBytes('B'))
      await rename(replacement, racing)
      ++replaced
    }
  }
  await refuses(claim(racing, 1, racingSha), /moved or was replaced/, 'late replacement accepted')
  engineHook = null
  assert.equal(replaced, 1, 'the racing replacement never ran, so the late-replacement refusal proved nothing')
  // Selection from before the failure is untouched and usable.
  assert.equal((await call('targets', firstPage.sourceId, 0)).targets[0].id, 'B-0')

  // The engine disagreeing about the digest, page or count is refused.
  for (const wrong of [{ sha256: 'f'.repeat(64) }, { pageIndex: 2 }, { pageCount: 9 }]) {
    resultPatch = wrong
    await refuses(claim(fileB, 1, shaB), /no longer matches the binder/, `engine disagreement ${JSON.stringify(wrong)} accepted`)
  }
  resultPatch = null
  assert.equal((await call('targets', firstPage.sourceId, 0)).targets[0].id, 'B-0')

  // ---- Choose original for this page (reopened binder): only a native pick can nominate a file. ----
  assert.equal(dialogCalls, 0, 'nothing above may open a native dialog')
  const pick = (file) => {
    nextPick = file === null ? { canceled: true, filePaths: [] } : { canceled: false, filePaths: [file] }
    ++nativeDialogs
  }
  const record = (digest, sourceIndex) => ({ sha256: digest, sourceIndex })
  const pickRefused = async (file, request, why, label) => {
    pick(file)
    const calls = engineCalls.length
    await assert.rejects(() => call('chooseOriginal', request), why, label)
    assert.equal(nextPick, null, `${label}: the native dialog was not the source of the file`)
    return calls
  }
  // Whatever is selected must survive a refusal, cancel or error, and stay usable.
  const stillSelected = async (selection, id, index) => {
    assert.equal((await call('targets', selection.sourceId, index)).targets[0].id, id, 'earlier selection was lost')
  }
  const grantsBefore = [...allowedInputs].sort()

  // Two distinct same-named files: the fingerprint, not the name or folder, picks the right one.
  pick(fileB)
  const chosenB = await call('chooseOriginal', record(shaB, 1))
  assert.equal(chosenB.name, 'Statement.pdf')
  assert.equal(chosenB.folder, folderB, 'display folder must keep the chosen spelling')
  assert.equal(chosenB.sha256, shaB)
  assert.equal(chosenB.pageIndex, 1, 'recorded physical page two is index 1, not binder position')
  assert.equal(chosenB.pageCount, 3)
  assert.equal(engineCalls.at(-1).path, native(fileB))
  assert.equal(engineCalls.at(-1).pageIndex, 1)
  assert.equal(engineCalls.at(-1).expectedSha256, shaB)
  assert.equal((await call('targets', chosenB.sourceId, chosenB.pageIndex, chosenB.sha256)).targets[0].id, 'B-1')
  await assert.rejects(() => call('targets', firstPage.sourceId, 0), /Select the saved PDF again/)

  pick(fileA)
  const chosenA = await call('chooseOriginal', record(shaA, 1))
  assert.equal(chosenA.folder, folderA)
  assert.equal((await call('targets', chosenA.sourceId, chosenA.pageIndex, chosenA.sha256)).targets[0].id, 'A-1')
  await assert.rejects(() => call('targets', chosenB.sourceId, 1), /Select the saved PDF again/)

  // The recorded physical page is used, including page one and the last page.
  pick(fileB)
  assert.equal((await call('chooseOriginal', record(shaB, 0))).pageIndex, 0)
  pick(fileB)
  const lastPage = await call('chooseOriginal', record(shaB, 2))
  assert.equal(lastPage.pageIndex, 2)
  assert.equal(engineCalls.at(-1).pageIndex, 2)
  assert.equal(engineCalls.at(-1).path, native(fileB))
  assert.equal((await call('targets', lastPage.sourceId, 2)).targets[0].id, 'B-2')

  // A path in the request is ignored: the renderer cannot nominate a file, and the dialog is used every time.
  pick(fileB)
  const ignoredPath = await call('chooseOriginal', { ...record(shaB, 1), path: fileA })
  assert.equal(ignoredPath.folder, folderB, 'a path in the request chose the file')
  assert.equal(engineCalls.at(-1).path, native(fileB), 'a path in the request chose the file')
  pick(null)
  const beforeIgnored = engineCalls.length
  assert.equal(await call('chooseOriginal', { ...record(shaA, 1), path: fileA }), null)
  assert.equal(engineCalls.length, beforeIgnored, 'a path in the request was read after cancel')
  await stillSelected(ignoredPath, 'B-1', 1)

  // Wrong pick: the other same-named file, a different file, or one the binder never recorded.
  let calls = await pickRefused(fileA, record(shaB, 1), /not the original recorded for this page/, 'wrong same-named file accepted')
  assert.equal(engineCalls.length, calls, 'engine ran for a wrong pick')
  await pickRefused(fileB, record(shaA, 1), /not the original recorded for this page/, 'reverse wrong file accepted')
  await pickRefused(manual, record(shaB, 1), /not the original recorded for this page/, 'manual file accepted')
  const lookalike = path.join(folderB, 'Statement copy.pdf')
  await writeFile(lookalike, pdfBytes('A'))
  await pickRefused(lookalike, record(shaB, 1), /not the original recorded for this page/, 'nearby file accepted')
  const edited = path.join(folderB, 'Edited.pdf')
  await writeFile(edited, Buffer.concat([pdfBytes('B'), Buffer.from('%edited\n')]))
  await pickRefused(edited, record(shaB, 1), /not the original recorded for this page/, 'edited file accepted')
  // The rejected file is never used afterwards, and the earlier selection is untouched.
  const rejected = [lookalike, edited, manual].flatMap((file) => [file, native(file)])
  assert.equal(engineCalls.filter((c) => rejected.includes(c.path) && c.cmd === 'edit_copy_targets' &&
    c.expectedSha256 === shaB).length, 0)
  await stillSelected(ignoredPath, 'B-1', 1)

  // The same bytes under another name and folder are the same original: bytes decide, not names.
  const renamedCopy = path.join(folderA, 'Renamed statement.pdf')
  await writeFile(renamedCopy, pdfBytes('B'))
  pick(renamedCopy)
  const byBytes = await call('chooseOriginal', record(shaB, 1))
  assert.equal(byBytes.name, 'Renamed statement.pdf')
  assert.equal((await call('targets', byBytes.sourceId, 1)).targets[0].id, 'B-1')

  // The recorded page must exist, and unsupported PDFs keep the editor's usual explanation.
  await pickRefused(fileB, record(shaB, 3), /no page 4/, 'missing physical page accepted')
  await stillSelected(byBytes, 'B-1', 1)
  const taggedBytes = Buffer.from('%PDF-1.7\nTagged\n')
  await pickRefused(tagged, record(sha(taggedBytes), 0), /Tagged PDFs cannot be edited as a copy/, 'unsupported PDF accepted')
  await stillSelected(byBytes, 'B-1', 1)

  // Not a PDF, vanished, binder working copy and private staging files.
  await pickRefused(sheet, record(sha('not a pdf'), 0), /not a PDF/, 'non-PDF accepted')
  await pickRefused(renamed, record(shaA, 0), /not a PDF/, 'PDF bytes under an image name accepted')
  await pickRefused(path.join(folderB, 'Gone.pdf'), record(shaB, 1), /no longer available/, 'missing file accepted')
  await pickRefused(working, record(shaA, 1), /binder’s own working PDF/, 'working copy accepted')
  await pickRefused(stage, record(shaA, 1), /binder’s own working PDF/, 'staging file accepted')
  await stillSelected(byBytes, 'B-1', 1)

  // Cancel (both shapes) changes nothing and reads nothing.
  const beforeCancel = engineCalls.length
  pick(null)
  assert.equal(await call('chooseOriginal', record(shaB, 1)), null)
  nextPick = { canceled: false, filePaths: [] }
  ++nativeDialogs
  assert.equal(await call('chooseOriginal', record(shaB, 1)), null)
  assert.equal(engineCalls.length, beforeCancel, 'engine ran after cancel')
  await stillSelected(byBytes, 'B-1', 1)
  // A picker that cannot open is an explained error, not a selection.
  nextPick = 'throw'
  ++nativeDialogs
  await assert.rejects(() => call('chooseOriginal', record(shaB, 1)), /picker could not open/)
  await stillSelected(byBytes, 'B-1', 1)

  // Missing or unusable origin: refused before any dialog opens, with the automatic-matching explanation.
  const dialogsBefore = dialogCalls
  for (const bad of [undefined, null, 'text', {}, record('not-a-digest', 1), record(shaB, -1), record(shaB, 1.5),
    record(shaB, '1'), record(shaB.toUpperCase(), 1), record(shaB, Number.MAX_SAFE_INTEGER + 1)]) {
    await assert.rejects(() => call('chooseOriginal', bad), /no usable recorded original.*cannot be matched automatically/,
      `accepted ${JSON.stringify(bad)}`)
  }
  assert.equal(dialogCalls, dialogsBefore, 'a dialog opened without a usable recorded origin')
  await stillSelected(byBytes, 'B-1', 1)

  // Picking never grants anything: the file is not added to the session's input grants.
  const ungranted = path.join(folderA, 'Ungranted.pdf')
  await writeFile(ungranted, pdfBytes('B'))
  pick(ungranted)
  await call('chooseOriginal', record(shaB, 1))
  assert.deepEqual([...allowedInputs].sort(), grantsBefore, 'choosing an original widened the input grants')
  await refuses(claim(ungranted, 1, shaB), /not opened from your computer/, 'a chosen file became a binder grant')

  // Manual fallback is unchanged: the ordinary chooser works after every refusal and still starts at page one.
  process.env.WPT_DEV_EDIT_COPY_SOURCE = manual
  const afterRefusals = await call('open')
  assert.equal(afterRefusals.name, 'Manual.pdf')
  assert.equal('pageIndex' in afterRefusals, false, 'ordinary chooser must not carry a physical page')
  assert.equal((await call('targets', afterRefusals.sourceId, 0)).targets[0].id, 'M-0')
  await assert.rejects(() => call('targets', byBytes.sourceId, 1), /Select the saved PDF again/)
  // A refused pick leaves a manual selection in place too.
  await pickRefused(fileA, record(shaB, 1), /not the original recorded for this page/, 'wrong file replaced the manual choice')
  assert.equal((await call('targets', afterRefusals.sourceId, 0)).targets[0].id, 'M-0')
  delete process.env.WPT_DEV_EDIT_COPY_SOURCE

  // Finish: none of the files the binder holds were touched, and the ordinary chooser still opens.
  await unchanged()
  assert.equal(dialogCalls, nativeDialogs, 'only the scripted native picks opened a dialog')
  process.env.WPT_DEV_EDIT_COPY_SOURCE = manual
  assert.equal((await call('open')).name, 'Manual.pdf')

  // The boundary itself, with differing legacy and native spellings (a Windows 8.3 short path
  // against its long name). The grant check keeps deciding authorization; the result is native.
  const shortPath = path.join(path.parse(fileB).root, 'LEGACY~1', 'STATEM~1.PDF')
  const longPath = path.join(path.parse(fileB).root, 'Legacy Folder', 'Statement.pdf')
  const otherPath = path.join(path.parse(fileB).root, 'Legacy Folder', 'Other.pdf')
  const spelled = (file) => ({ [shortPath]: longPath, [longPath]: longPath, [otherPath]: otherPath })[file] ??
    (() => { throw Error('ENOENT') })()
  assert.equal(authorizeNativeOriginal(longPath, () => shortPath, spelled), longPath)
  assert.equal(authorizeNativeOriginal(shortPath, () => shortPath, spelled), longPath)
  // A denied grant stays denied, and a grant spelled for another file is refused.
  assert.throws(() => authorizeNativeOriginal(longPath, () => { throw Error('refused') }, spelled), /refused/)
  assert.throws(() => authorizeNativeOriginal(longPath, () => otherPath, spelled), /has changed/)
  assert.throws(() => authorizeNativeOriginal(longPath, () => path.join(path.parse(fileB).root, 'Gone.pdf'), spelled), /ENOENT/)

  // Wrong file at the real boundary: a grant that names a different file than the one chosen.
  const wrongGrant = new Map()
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (channel, fn) => wrongGrant.set(channel, fn) } }
    return originalLoad.call(this, name, parent, isMain)
  }
  delete require.cache[require.resolve(mainBundle)]
  const wrong = require(mainBundle)
  Module._load = originalLoad
  const callsBeforeWrong = engineCalls.length
  wrong.registerEditCopyIpc({ assertTrusted: () => {}, hiddenDevTest: true, defaultDir: async () => root,
    dialog: { showOpenDialog: async () => { throw Error('unexpected dialog') }, showSaveDialog: async () => { throw Error('unexpected') } },
    authorizeOriginal: () => native(fileA),
    runEngine: async (command) => { engineCalls.push(command); throw Error('engine must not run') } })
  await assert.rejects(() => wrongGrant.get('editCopy:openOriginal')(event, claim(fileB, 1, shaB)),
    /not opened from your computer/, 'a grant for another file was accepted')
  assert.equal(engineCalls.length, callsBeforeWrong, 'engine ran for a grant naming another file')

  // Without a main-process grant checker the action refuses but the chooser is unaffected.
  const bare = new Map()
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (channel, fn) => bare.set(channel, fn) } }
    return originalLoad.call(this, name, parent, isMain)
  }
  delete require.cache[require.resolve(mainBundle)]
  const fresh = require(mainBundle)
  Module._load = originalLoad
  fresh.registerEditCopyIpc({ assertTrusted: () => {}, hiddenDevTest: true, defaultDir: async () => root,
    dialog: { showOpenDialog: async () => { throw Error('unexpected dialog') }, showSaveDialog: async () => { throw Error('unexpected') } },
    runEngine: async () => { throw Error('engine must not run') } })
  await assert.rejects(() => bare.get('editCopy:openOriginal')(event, claim(fileB, 1, shaB)), /no verified original/)
  assert.equal((await bare.get('editCopy:open')(event)).name, 'Manual.pdf')

  console.log('verify-edit-copy-original-ipc: ok')
} finally {
  delete process.env.WPT_DEV_EDIT_COPY_SOURCE
  await rm(root, { recursive: true, force: true })
}
